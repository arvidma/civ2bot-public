package rfb

import (
	"bufio"
	"encoding/binary"
	"fmt"
	"io"
	"log"
	"net"
	"sync"
	"time"
)

// Canvas is the picture a Server hands to its viewers.
type Canvas struct {
	mu      sync.RWMutex
	img     Image
	gen     uint64
	changed chan struct{}
}

// NewCanvas returns a black canvas. Its unused fourth byte is 255 throughout: RFB says viewers ignore it, but
// noVNC takes it for alpha, and 0 would make the picture transparent.
func NewCanvas(width, height int) *Canvas {
	img := NewImage(width, height)
	for i := 3; i < len(img.Pix); i += 4 {
		img.Pix[i] = 255
	}
	return &Canvas{img: img, changed: make(chan struct{})}
}

func (c *Canvas) Size() (int, int) { return c.img.Width, c.img.Height }

// Update lets f change the picture, then tells every viewer that it changed.
func (c *Canvas) Update(f func(img Image)) {
	c.mu.Lock()
	defer c.mu.Unlock()
	f(c.img)
	c.gen++
	close(c.changed)
	c.changed = make(chan struct{})
}

// copyTo copies the picture into dst (same size) and returns its generation and a channel closed on the next change.
func (c *Canvas) copyTo(dst []byte) (uint64, <-chan struct{}) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	copy(dst, c.img.Pix)
	return c.gen, c.changed
}

func (c *Canvas) state() (uint64, <-chan struct{}) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.gen, c.changed
}

// Controls receives what viewers do. It is the only place viewer input goes: a Server never passes it on to a Source.
type Controls interface {
	Key(keysym uint32) // a key was pressed
	Click(x, y int)    // the left button was pressed at (x, y) on the canvas
}

// Server serves a Canvas to any number of RFB viewers (security type None; bind it to a trusted network).
type Server struct {
	Canvas   *Canvas
	Controls Controls // may be nil: input is then read and dropped
	Demand   *Demand  // counts connected viewers; may be nil
	Name     string   // the desktop name viewers show
	Logf     func(format string, args ...any)
}

func (s *Server) logf(format string, args ...any) {
	if s.Logf != nil {
		s.Logf(format, args...)
	} else {
		log.Printf(format, args...)
	}
}

// Serve accepts viewers on l until it fails.
func (s *Server) Serve(l net.Listener) error {
	for {
		conn, err := l.Accept()
		if err != nil {
			return err
		}
		go s.ServeConn(conn, conn.RemoteAddr().String())
	}
}

type deadliner interface{ SetDeadline(time.Time) error }

// ServeConn talks RFB with one viewer over conn until the viewer leaves or breaks the protocol, then closes conn.
func (s *Server) ServeConn(conn io.ReadWriteCloser, who string) {
	defer conn.Close()
	if d, ok := conn.(deadliner); ok {
		_ = d.SetDeadline(time.Now().Add(10 * time.Second))
	}
	r := bufio.NewReaderSize(conn, 4096)
	w := bufio.NewWriterSize(conn, 1<<16)
	if err := s.handshake(r, w); err != nil {
		s.logf("viewer %s: %v", who, err)
		return
	}
	if d, ok := conn.(deadliner); ok {
		_ = d.SetDeadline(time.Time{})
	}
	if s.Demand != nil {
		s.Demand.Add(1)
		defer s.Demand.Add(-1)
	}
	s.logf("viewer %s: connected", who)
	v := &viewer{server: s, wake: make(chan struct{}, 1), done: make(chan struct{}), pf: RGBX}
	go func() {
		err := v.read(r)
		v.mu.Lock()
		v.err = err
		v.mu.Unlock()
		close(v.done)
		conn.Close() // unblocks a pending write
	}()
	werr := v.write(w)
	<-v.done
	v.mu.Lock()
	defer v.mu.Unlock()
	if v.err != nil && v.err != io.EOF {
		s.logf("viewer %s: %v", who, v.err)
	} else if werr != nil && werr != errViewerGone {
		s.logf("viewer %s: %v", who, werr)
	}
	s.logf("viewer %s: disconnected", who)
}

func (s *Server) handshake(r *bufio.Reader, w *bufio.Writer) error {
	if _, err := w.Write(versionString(8)); err != nil {
		return err
	}
	if err := w.Flush(); err != nil {
		return err
	}
	b := make([]byte, 12)
	if _, err := io.ReadFull(r, b); err != nil {
		return err
	}
	minor, err := protocolVersion(b)
	if err != nil {
		return err
	}
	if minor == 3 {
		_ = binary.Write(w, binary.BigEndian, uint32(secNone))
	} else {
		_, _ = w.Write([]byte{1, secNone})
		if err := w.Flush(); err != nil {
			return err
		}
		choice, err := r.ReadByte()
		if err != nil {
			return err
		}
		if choice != secNone {
			if minor == 8 {
				_ = binary.Write(w, binary.BigEndian, uint32(1))
				writeReason(w, "only security type None is offered")
				_ = w.Flush()
			}
			return fmt.Errorf("viewer chose security type %d", choice)
		}
		if minor == 8 {
			_ = binary.Write(w, binary.BigEndian, uint32(0))
		}
	}
	if err := w.Flush(); err != nil {
		return err
	}
	if _, err := r.ReadByte(); err != nil { // ClientInit; every viewer shares the canvas whatever it asks for
		return err
	}
	width, height := s.Canvas.Size()
	init := make([]byte, 4, 24+len(s.Name))
	binary.BigEndian.PutUint16(init, uint16(width))
	binary.BigEndian.PutUint16(init[2:], uint16(height))
	init = append(init, RGBX.marshal()...)
	init = binary.BigEndian.AppendUint32(init, uint32(len(s.Name)))
	init = append(init, s.Name...)
	if _, err := w.Write(init); err != nil {
		return err
	}
	return w.Flush()
}

var errViewerGone = fmt.Errorf("viewer gone")

// viewer is the state of one connected viewer. read() parses what it sends; write() sends it the canvas.
type viewer struct {
	server *Server
	wake   chan struct{} // read() has recorded a new update request
	done   chan struct{} // read() has returned

	mu          sync.Mutex
	pf          PixelFormat
	pending     bool // an update request is waiting for an answer
	incremental bool // ... and all of them were incremental
	err         error
}

func (v *viewer) read(r *bufio.Reader) error {
	var buttons byte
	for {
		t, err := r.ReadByte()
		if err != nil {
			return err
		}
		switch t {
		case msgSetPixelFormat:
			b := make([]byte, 19)
			if _, err := io.ReadFull(r, b); err != nil {
				return err
			}
			pf := unmarshalPixelFormat(b[3:])
			if err := pf.validForServer(); err != nil {
				return err
			}
			v.mu.Lock()
			v.pf = pf
			v.mu.Unlock()
		case msgSetEncodings: // every viewer understands Raw, which is all this server sends
			b := make([]byte, 3)
			if _, err := io.ReadFull(r, b); err != nil {
				return err
			}
			if _, err := r.Discard(4 * int(binary.BigEndian.Uint16(b[1:]))); err != nil {
				return err
			}
		case msgFramebufferUpdateRequest:
			b := make([]byte, 9)
			if _, err := io.ReadFull(r, b); err != nil {
				return err
			}
			v.mu.Lock()
			if !v.pending {
				v.incremental = true
			}
			v.pending = true
			v.incremental = v.incremental && b[0] != 0
			v.mu.Unlock()
			select {
			case v.wake <- struct{}{}:
			default:
			}
		case msgKeyEvent:
			b := make([]byte, 7)
			if _, err := io.ReadFull(r, b); err != nil {
				return err
			}
			if b[0] != 0 && v.server.Controls != nil {
				v.server.Controls.Key(binary.BigEndian.Uint32(b[3:]))
			}
		case msgPointerEvent:
			b := make([]byte, 5)
			if _, err := io.ReadFull(r, b); err != nil {
				return err
			}
			pressed := b[0] &^ buttons
			buttons = b[0]
			if pressed&1 != 0 && v.server.Controls != nil {
				v.server.Controls.Click(int(binary.BigEndian.Uint16(b[1:])), int(binary.BigEndian.Uint16(b[3:])))
			}
		case msgClientCutText:
			b := make([]byte, 7)
			if _, err := io.ReadFull(r, b); err != nil {
				return err
			}
			n := binary.BigEndian.Uint32(b[3:])
			if n > maxCutText {
				return fmt.Errorf("clipboard text of %d bytes", n)
			}
			if _, err := r.Discard(int(n)); err != nil {
				return err
			}
		default:
			return fmt.Errorf("unsupported client message type %d", t)
		}
	}
}

// blockSize is the side of the squares compared to find what changed since the last update sent.
const blockSize = 64

func (v *viewer) write(w *bufio.Writer) error {
	canvas := v.server.Canvas
	width, height := canvas.Size()
	shadow := make([]byte, width*height*4) // what this viewer has
	current := make([]byte, width*height*4)
	var sentGen uint64
	sentAny := false
	for {
		gen, changed := canvas.state()
		v.mu.Lock()
		pending, incremental, pf := v.pending, v.incremental, v.pf
		v.mu.Unlock()
		if !pending || (incremental && sentAny && gen == sentGen) {
			select {
			case <-v.done:
				return errViewerGone
			case <-v.wake:
			case <-changed:
			}
			continue
		}
		v.mu.Lock()
		v.pending = false
		v.mu.Unlock()
		sentGen, _ = canvas.copyTo(current)
		var rects []rect
		if incremental && sentAny {
			rects = changedRects(shadow, current, width, height)
		} else {
			rects = []rect{{0, 0, width, height}}
		}
		sentAny = true
		shadow, current = current, shadow
		if len(rects) == 0 { // the canvas was redrawn to the same picture: keep the request for the next change
			v.mu.Lock()
			v.pending = true
			v.mu.Unlock()
			continue
		}
		if err := writeUpdate(w, Image{Width: width, Height: height, Pix: shadow}, rects, pf); err != nil {
			return err
		}
	}
}

type rect struct{ x, y, w, h int }

// changedRects compares two pictures block by block and returns the blocks that differ, runs of neighbours in a
// row of blocks merged into one rectangle. The last block of a row or column is narrower where the picture's size
// is no multiple of blockSize; a run reaching the right edge ends there.
func changedRects(old, cur []byte, width, height int) []rect {
	var out []rect
	stride := width * 4
	for by := 0; by < height; by += blockSize {
		bh := min(blockSize, height-by)
		run := -1 // x where the current run of changed blocks started
		for bx := 0; bx < width; bx += blockSize {
			bw := min(blockSize, width-bx)
			dirty := false
			for y := by; y < by+bh && !dirty; y++ {
				off := y*stride + bx*4
				dirty = string(old[off:off+bw*4]) != string(cur[off:off+bw*4])
			}
			if dirty && run < 0 {
				run = bx
			} else if !dirty && run >= 0 {
				out = append(out, rect{run, by, bx - run, bh})
				run = -1
			}
		}
		if run >= 0 {
			out = append(out, rect{run, by, width - run, bh})
		}
	}
	return out
}

func writeUpdate(w *bufio.Writer, img Image, rects []rect, pf PixelFormat) error {
	head := []byte{msgFramebufferUpdate, 0, 0, 0}
	binary.BigEndian.PutUint16(head[2:], uint16(len(rects)))
	if _, err := w.Write(head); err != nil {
		return err
	}
	var row []byte
	for _, r := range rects {
		rh := make([]byte, 12)
		binary.BigEndian.PutUint16(rh, uint16(r.x))
		binary.BigEndian.PutUint16(rh[2:], uint16(r.y))
		binary.BigEndian.PutUint16(rh[4:], uint16(r.w))
		binary.BigEndian.PutUint16(rh[6:], uint16(r.h))
		binary.BigEndian.PutUint32(rh[8:], uint32(encRaw))
		if _, err := w.Write(rh); err != nil {
			return err
		}
		for y := r.y; y < r.y+r.h; y++ {
			off := (y*img.Width + r.x) * 4
			row = encodePixels(row[:0], img.Pix[off:off+r.w*4], pf)
			if _, err := w.Write(row); err != nil {
				return err
			}
		}
	}
	return w.Flush()
}

// encodePixels appends RGBX pixels to dst in the viewer's pixel format.
func encodePixels(dst, rgbx []byte, pf PixelFormat) []byte {
	if pf == RGBX {
		return append(dst, rgbx...)
	}
	bytes := int(pf.BitsPerPixel / 8)
	for i := 0; i+3 < len(rgbx); i += 4 {
		v := scale(rgbx[i], pf.RedMax)<<pf.RedShift | scale(rgbx[i+1], pf.GreenMax)<<pf.GreenShift |
			scale(rgbx[i+2], pf.BlueMax)<<pf.BlueShift
		for b := 0; b < bytes; b++ {
			shift := 8 * b
			if pf.BigEndian {
				shift = 8 * (bytes - 1 - b)
			}
			dst = append(dst, byte(v>>shift))
		}
	}
	return dst
}

func scale(c byte, max uint16) uint32 { return (uint32(c)*uint32(max) + 127) / 255 }
