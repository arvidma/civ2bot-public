package rfb

import (
	"bufio"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"sync"
	"time"
)

// Image is a picture in RGBX (4 bytes per pixel, see RGBX), rows top to bottom.
type Image struct {
	Width, Height int
	Pix           []byte
}

// NewImage returns a black image.
func NewImage(w, h int) Image { return Image{Width: w, Height: h, Pix: make([]byte, w*h*4)} }

// Demand tells sources whether anybody is watching. Sources connect only while the count is above zero.
type Demand struct {
	mu      sync.Mutex
	n       int
	changed chan struct{}
}

func NewDemand() *Demand { return &Demand{changed: make(chan struct{})} }

// Add changes the number of watchers by delta.
func (d *Demand) Add(delta int) {
	d.mu.Lock()
	defer d.mu.Unlock()
	before := d.n > 0
	d.n += delta
	if (d.n > 0) != before {
		close(d.changed)
		d.changed = make(chan struct{})
	}
}

// State returns whether anybody is watching, and a channel that is closed when that changes.
func (d *Demand) State() (bool, <-chan struct{}) {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.n > 0, d.changed
}

// Source is a watch-only RFB client for one server. It keeps the server's latest framebuffer.
//
// After the handshake (protocol version, security type None, the shared flag) it can put exactly three kinds of
// message on the wire: SetPixelFormat, SetEncodings and FramebufferUpdateRequest (see watchOnlyWriter). There is no code here that could send KeyEvent, PointerEvent or ClientCutText, so the
// server it watches never receives input from vncgrid.
//
// A source with Fit set is the one exception to "three": it draws a picture of its own (the scoreboard) rather
// than showing a screen, so it is asked to draw at the size of the place it is given (Want) with a fourth message,
// SetDesktopSize - and only once the server has said it takes such requests. A source without Fit does not even
// tell its server that it knows the extension: a game's screen is never resized from here.
type Source struct {
	Name, Addr  string
	MinInterval time.Duration // shortest time between two update requests (the frame rate)
	Linger      time.Duration // how long to stay connected after the last watcher left
	Fit         bool          // ask the server for a picture of the size wanted (Want)
	Logf        func(format string, args ...any)

	mu             sync.Mutex
	img            Image
	gen            uint64
	connected      bool
	wantW, wantH   int           // the size wanted (Want); 0: none yet
	askedW, askedH int           // the last size asked of this session's server
	resizable      bool          // this session's server has said it takes size requests
	ask            chan struct{} // wakes this session's asker; nil between sessions
}

// Want says what size the source's picture is shown at. A source with Fit asks its server for exactly that, so
// nothing has to be scaled; for any other source it does nothing.
func (s *Source) Want(w, h int) {
	if !s.Fit || w <= 0 || h <= 0 {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if w != s.wantW || h != s.wantH {
		s.wantW, s.wantH = w, h
		s.wakeAsker()
	}
}

// wakeAsker tells the session's asker to look again. The caller holds s.mu.
func (s *Source) wakeAsker() {
	if s.ask != nil {
		select {
		case s.ask <- struct{}{}:
		default:
		}
	}
}

// askSizes sends the size wanted to the server whenever it is one the server could be asked for and has not been:
// the server takes requests, the picture is not that size already, and that size was not the last one asked.
func (s *Source) askSizes(ctx context.Context, w watchOnlyWriter, ask <-chan struct{}) {
	for {
		select {
		case <-ctx.Done():
			return
		case <-ask:
		}
		s.mu.Lock()
		width, height := s.wantW, s.wantH
		due := s.resizable && width > 0 && (width != s.img.Width || height != s.img.Height) &&
			(width != s.askedW || height != s.askedH)
		if due {
			s.askedW, s.askedH = width, height
		}
		s.mu.Unlock()
		if due {
			if err := w.setDesktopSize(width, height); err != nil {
				return // the receiving side sees the broken connection too
			}
		}
	}
}

// Generation changes whenever the picture or the connection state does.
func (s *Source) Generation() uint64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.gen
}

// Read calls f with the latest frame and whether the source is connected, and returns the frame's generation.
// The image is only valid inside f: copy what you keep.
func (s *Source) Read(f func(img Image, connected bool)) uint64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	f(s.img, s.connected)
	return s.gen
}

func (s *Source) logf(format string, args ...any) {
	if s.Logf != nil {
		s.Logf(format, args...)
	} else {
		log.Printf(format, args...)
	}
}

func (s *Source) setConnected(v bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.connected != v {
		s.connected = v
		s.gen++
	}
}

// Run connects whenever demand says somebody is watching, and reconnects with backoff after failures, until ctx ends.
func (s *Source) Run(ctx context.Context, demand *Demand) {
	backoff := 500 * time.Millisecond
	for ctx.Err() == nil {
		if !waitFor(ctx, demand, true) {
			return
		}
		start := time.Now()
		err := s.session(ctx, demand)
		s.setConnected(false)
		if ctx.Err() != nil {
			return
		}
		if err == nil {
			s.logf("%s: disconnected (nobody watching)", s.Name)
			backoff = 500 * time.Millisecond
			continue
		}
		if time.Since(start) > 30*time.Second {
			backoff = 500 * time.Millisecond
		}
		s.logf("%s: %v (retrying in %v)", s.Name, err, backoff)
		select {
		case <-ctx.Done():
			return
		case <-time.After(backoff):
		}
		backoff = min(2*backoff, 10*time.Second)
	}
}

// waitFor blocks until demand is active (want=true) or ctx ends; it reports false if ctx ended.
func waitFor(ctx context.Context, demand *Demand, want bool) bool {
	for {
		active, changed := demand.State()
		if active == want {
			return true
		}
		select {
		case <-ctx.Done():
			return false
		case <-changed:
		}
	}
}

// errIdle ends a session because nobody has been watching for Linger.
var errIdle = errors.New("idle")

func (s *Source) session(ctx context.Context, demand *Demand) error {
	dialer := net.Dialer{Timeout: 5 * time.Second}
	conn, err := dialer.DialContext(ctx, "tcp", s.Addr)
	if err != nil {
		return err
	}
	sctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	go func() { <-sctx.Done(); conn.Close() }()
	go s.closeWhenIdle(sctx, cancel, demand)

	_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
	r := bufio.NewReaderSize(conn, 1<<16)
	w := watchOnlyWriter{&lockedWriter{w: conn}}
	img, err := handshake(r, conn)
	if err != nil {
		return err
	}
	_ = conn.SetDeadline(time.Time{})
	if err := w.setPixelFormat(RGBX); err != nil {
		return err
	}
	encodings := []int32{encRaw, encCopyRect, encDesktopSize}
	if s.Fit {
		encodings = append(encodings, encExtendedDesktopSize)
	}
	if err := w.setEncodings(encodings...); err != nil {
		return err
	}
	ask := make(chan struct{}, 1)
	s.mu.Lock()
	s.img, s.connected = img, true
	s.resizable, s.askedW, s.askedH, s.ask = false, 0, 0, ask
	s.gen++
	s.mu.Unlock()
	defer func() { s.mu.Lock(); s.ask = nil; s.mu.Unlock() }()
	if s.Fit {
		go s.askSizes(sctx, w, ask)
	}
	s.logf("%s: connected to %s (%dx%d)", s.Name, s.Addr, img.Width, img.Height)

	err = s.receive(sctx, r, w)
	if cause := context.Cause(sctx); errors.Is(cause, errIdle) {
		return nil
	} else if ctx.Err() != nil {
		return ctx.Err()
	}
	return err
}

func (s *Source) closeWhenIdle(ctx context.Context, cancel context.CancelCauseFunc, demand *Demand) {
	for {
		if !waitFor(ctx, demand, false) {
			return
		}
		_, changed := demand.State()
		select {
		case <-ctx.Done():
			return
		case <-changed: // somebody came back
		case <-time.After(s.Linger):
			cancel(errIdle)
			return
		}
	}
}

// handshake runs the protocol version, security (None only) and initialisation phases (RFC 6143 §7.1-7.3).
func handshake(r *bufio.Reader, w io.Writer) (Image, error) {
	b := make([]byte, 12)
	if _, err := io.ReadFull(r, b); err != nil {
		return Image{}, err
	}
	minor, err := protocolVersion(b)
	if err != nil {
		return Image{}, err
	}
	if _, err := w.Write(versionString(minor)); err != nil {
		return Image{}, err
	}
	if minor == 3 {
		var sec uint32
		if err := binary.Read(r, binary.BigEndian, &sec); err != nil {
			return Image{}, err
		}
		if sec == secInvalid {
			return Image{}, fmt.Errorf("refused: %s", readReason(r))
		}
		if sec != secNone {
			return Image{}, fmt.Errorf("server requires security type %d; only None is supported", sec)
		}
	} else {
		n, err := r.ReadByte()
		if err != nil {
			return Image{}, err
		}
		if n == 0 {
			return Image{}, fmt.Errorf("refused: %s", readReason(r))
		}
		types := make([]byte, n)
		if _, err := io.ReadFull(r, types); err != nil {
			return Image{}, err
		}
		found := false
		for _, t := range types {
			found = found || t == secNone
		}
		if !found {
			return Image{}, fmt.Errorf("server offers security types %v; only None (1) is supported", types)
		}
		if _, err := w.Write([]byte{secNone}); err != nil {
			return Image{}, err
		}
		if minor == 8 {
			var result uint32
			if err := binary.Read(r, binary.BigEndian, &result); err != nil {
				return Image{}, err
			}
			if result != 0 {
				return Image{}, fmt.Errorf("security failed: %s", readReason(r))
			}
		}
	}
	if _, err := w.Write([]byte{1}); err != nil { // ClientInit: shared, so other viewers stay connected
		return Image{}, err
	}
	head := make([]byte, 24)
	if _, err := io.ReadFull(r, head); err != nil {
		return Image{}, err
	}
	width, height := int(binary.BigEndian.Uint16(head)), int(binary.BigEndian.Uint16(head[2:]))
	if width == 0 || height == 0 || width > MaxDimension || height > MaxDimension {
		return Image{}, fmt.Errorf("unreasonable framebuffer size %dx%d", width, height)
	}
	nameLen := binary.BigEndian.Uint32(head[20:])
	if nameLen > 4096 {
		return Image{}, fmt.Errorf("desktop name of %d bytes", nameLen)
	}
	if _, err := r.Discard(int(nameLen)); err != nil {
		return Image{}, err
	}
	return NewImage(width, height), nil
}

// receive handles server messages and asks for the next update after each one, at most once per MinInterval.
func (s *Source) receive(ctx context.Context, r *bufio.Reader, w watchOnlyWriter) error {
	s.mu.Lock()
	width, height := s.img.Width, s.img.Height
	s.mu.Unlock()
	if err := w.updateRequest(false, width, height); err != nil {
		return err
	}
	lastRequest := time.Now()
	var buf []byte
	for {
		t, err := r.ReadByte()
		if err != nil {
			return err
		}
		switch t {
		case msgFramebufferUpdate:
			var resized bool
			if buf, resized, err = s.readUpdate(r, buf); err != nil {
				return err
			}
			if wait := s.MinInterval - time.Since(lastRequest); wait > 0 {
				select {
				case <-ctx.Done():
					return ctx.Err()
				case <-time.After(wait):
				}
			}
			s.mu.Lock()
			width, height = s.img.Width, s.img.Height
			s.mu.Unlock()
			if err := w.updateRequest(!resized, width, height); err != nil {
				return err
			}
			lastRequest = time.Now()
		case msgSetColourMapEntries: // not expected with a true-colour format; skip
			head := make([]byte, 5)
			if _, err := io.ReadFull(r, head); err != nil {
				return err
			}
			if _, err := r.Discard(6 * int(binary.BigEndian.Uint16(head[3:]))); err != nil {
				return err
			}
		case msgBell:
		case msgServerCutText:
			head := make([]byte, 7)
			if _, err := io.ReadFull(r, head); err != nil {
				return err
			}
			n := binary.BigEndian.Uint32(head[3:])
			if n > maxCutText {
				return fmt.Errorf("clipboard text of %d bytes", n)
			}
			if _, err := r.Discard(int(n)); err != nil {
				return err
			}
		default:
			return fmt.Errorf("unknown server message type %d", t)
		}
	}
}

// readUpdate applies one FramebufferUpdate. buf is reused between calls for raw pixel data.
func (s *Source) readUpdate(r *bufio.Reader, buf []byte) ([]byte, bool, error) {
	head := make([]byte, 3)
	if _, err := io.ReadFull(r, head); err != nil {
		return buf, false, err
	}
	resized := false
	rect := make([]byte, 12)
	for n := int(binary.BigEndian.Uint16(head[1:])); n > 0; n-- {
		if _, err := io.ReadFull(r, rect); err != nil {
			return buf, resized, err
		}
		x, y := int(binary.BigEndian.Uint16(rect)), int(binary.BigEndian.Uint16(rect[2:]))
		w, h := int(binary.BigEndian.Uint16(rect[4:])), int(binary.BigEndian.Uint16(rect[6:]))
		enc := int32(binary.BigEndian.Uint32(rect[8:]))
		switch enc {
		case encExtendedDesktopSize:
			// x is why it is sent (1: our own request), y how a request went (0: done); then the screens' layout
			screens := make([]byte, 4)
			if _, err := io.ReadFull(r, screens); err != nil {
				return buf, resized, err
			}
			if _, err := r.Discard(16 * int(screens[0])); err != nil {
				return buf, resized, err
			}
			if !s.Fit {
				return buf, resized, fmt.Errorf("server sent encoding %d, which was not asked for", enc)
			}
			s.mu.Lock()
			first := !s.resizable
			s.resizable = true
			same := w == s.img.Width && h == s.img.Height
			if first {
				s.wakeAsker()
			}
			s.mu.Unlock()
			if x == 1 && y != 0 {
				s.logf("%s: a picture of the size asked for is not served (status %d): scaled instead", s.Name, y)
				continue
			}
			if same {
				continue
			}
			fallthrough
		case encDesktopSize:
			if w == 0 || h == 0 || w > MaxDimension || h > MaxDimension {
				return buf, resized, fmt.Errorf("unreasonable framebuffer size %dx%d", w, h)
			}
			s.mu.Lock()
			s.img = NewImage(w, h) // a new slice: holders of the old snapshot keep a consistent picture
			s.gen++
			s.mu.Unlock()
			s.logf("%s: its picture is now %dx%d", s.Name, w, h)
			resized = true
			continue
		}
		s.mu.Lock()
		inside := x+w <= s.img.Width && y+h <= s.img.Height
		s.mu.Unlock()
		if !inside {
			return buf, resized, fmt.Errorf("rectangle %dx%d+%d+%d outside the framebuffer", w, h, x, y)
		}
		switch enc {
		case encRaw:
			size := w * h * 4
			if cap(buf) < size {
				buf = make([]byte, size)
			}
			buf = buf[:size]
			if _, err := io.ReadFull(r, buf); err != nil {
				return buf, resized, err
			}
			s.mu.Lock()
			for row := 0; row < h; row++ {
				off := ((y+row)*s.img.Width + x) * 4
				copy(s.img.Pix[off:off+w*4], buf[row*w*4:(row+1)*w*4])
			}
			s.mu.Unlock()
		case encCopyRect:
			src := make([]byte, 4)
			if _, err := io.ReadFull(r, src); err != nil {
				return buf, resized, err
			}
			sx, sy := int(binary.BigEndian.Uint16(src)), int(binary.BigEndian.Uint16(src[2:]))
			s.mu.Lock()
			if sx+w > s.img.Width || sy+h > s.img.Height {
				s.mu.Unlock()
				return buf, resized, fmt.Errorf("copy source %dx%d+%d+%d outside the framebuffer", w, h, sx, sy)
			}
			copyRect(s.img, sx, sy, x, y, w, h)
			s.mu.Unlock()
		default:
			return buf, resized, fmt.Errorf("server sent encoding %d, which was not asked for", enc)
		}
	}
	s.mu.Lock()
	s.gen++
	s.mu.Unlock()
	return buf, resized, nil
}

// copyRect copies a w×h block from (sx, sy) to (x, y) within img; the two may overlap.
func copyRect(img Image, sx, sy, x, y, w, h int) {
	stride := img.Width * 4
	rows := make([]int, h)
	for i := range rows {
		rows[i] = i
	}
	if sy < y { // copy bottom-up so the source rows are read before they are overwritten
		for i, j := 0, h-1; i < j; i, j = i+1, j-1 {
			rows[i], rows[j] = rows[j], rows[i]
		}
	}
	for _, row := range rows {
		from := (sy+row)*stride + sx*4
		to := (y+row)*stride + x*4
		copy(img.Pix[to:to+w*4], img.Pix[from:from+w*4]) // copy handles overlap within a row
	}
}

// lockedWriter lets the receiving side and the asker write whole messages to one connection.
type lockedWriter struct {
	mu sync.Mutex
	w  io.Writer
}

func (l *lockedWriter) Write(b []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.w.Write(b)
}

// watchOnlyWriter is the only way a Source writes to its server. Its methods are the complete list of client
// messages vncgrid sends to a source; input messages have no method here. Each writes its message in one call.
type watchOnlyWriter struct{ w io.Writer }

// setDesktopSize asks for a picture of that size, as one screen (sent only by a source with Fit: askSizes).
func (ww watchOnlyWriter) setDesktopSize(width, height int) error {
	b := make([]byte, 8+16)
	b[0] = msgSetDesktopSize
	binary.BigEndian.PutUint16(b[2:], uint16(width))
	binary.BigEndian.PutUint16(b[4:], uint16(height))
	b[6] = 1 // one screen: id 0 at (0, 0), of the whole size, no flags
	binary.BigEndian.PutUint16(b[16:], uint16(width))
	binary.BigEndian.PutUint16(b[18:], uint16(height))
	_, err := ww.w.Write(b)
	return err
}

func (ww watchOnlyWriter) setPixelFormat(pf PixelFormat) error {
	_, err := ww.w.Write(append([]byte{msgSetPixelFormat, 0, 0, 0}, pf.marshal()...))
	return err
}

func (ww watchOnlyWriter) setEncodings(encs ...int32) error {
	b := make([]byte, 4+4*len(encs))
	b[0] = msgSetEncodings
	binary.BigEndian.PutUint16(b[2:], uint16(len(encs)))
	for i, e := range encs {
		binary.BigEndian.PutUint32(b[4+4*i:], uint32(e))
	}
	_, err := ww.w.Write(b)
	return err
}

func (ww watchOnlyWriter) updateRequest(incremental bool, width, height int) error {
	b := make([]byte, 10)
	b[0], b[1] = msgFramebufferUpdateRequest, boolByte(incremental)
	binary.BigEndian.PutUint16(b[6:], uint16(width))
	binary.BigEndian.PutUint16(b[8:], uint16(height))
	_, err := ww.w.Write(b)
	return err
}
