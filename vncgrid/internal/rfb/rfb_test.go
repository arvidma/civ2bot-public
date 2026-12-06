package rfb

import (
	"bufio"
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"math/rand/v2"
	"net"
	"reflect"
	"sync"
	"testing"
	"time"
)

// fakeServer is a minimal RFB server for testing Source. It records the type of every message the client sends.
type fakeServer struct {
	t       *testing.T
	l       net.Listener
	minor   int
	width   int
	height  int
	updates func(w io.Writer, n int)             // writes the answer to the n-th update request (0-based)
	resize  func(w io.Writer, width, height int) // answers a SetDesktopSize; without it the message is an error

	mu        sync.Mutex
	types     []byte
	requests  []bool // incremental flag of each update request
	encodings []int32
	sizes     [][2]int // the sizes asked for
	closed    chan struct{}
}

func newFakeServer(t *testing.T, minor, width, height int) *fakeServer {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeServer{t: t, l: l, minor: minor, width: width, height: height, closed: make(chan struct{})}
	t.Cleanup(func() { l.Close() })
	return f
}

func (f *fakeServer) addr() string { return f.l.Addr().String() }

func (f *fakeServer) serveOne() {
	conn, err := f.l.Accept()
	if err != nil {
		return
	}
	defer close(f.closed)
	defer conn.Close()
	r := bufio.NewReader(conn)
	conn.Write(versionString(f.minor))
	b := make([]byte, 12)
	if _, err := io.ReadFull(r, b); err != nil {
		return
	}
	if f.minor == 3 {
		binary.Write(conn, binary.BigEndian, uint32(secNone))
	} else {
		conn.Write([]byte{2, 2, secNone}) // VNC authentication and None
		if c, _ := r.ReadByte(); c != secNone {
			f.t.Errorf("client chose security type %d", c)
		}
		if f.minor == 8 {
			binary.Write(conn, binary.BigEndian, uint32(0))
		}
	}
	r.ReadByte() // ClientInit
	init := binary.BigEndian.AppendUint16(nil, uint16(f.width))
	init = binary.BigEndian.AppendUint16(init, uint16(f.height))
	init = append(init, RGBX.marshal()...)
	init = binary.BigEndian.AppendUint32(init, 4)
	conn.Write(append(init, "fake"...))
	n := 0
	for {
		t, err := r.ReadByte()
		if err != nil {
			return
		}
		f.mu.Lock()
		f.types = append(f.types, t)
		f.mu.Unlock()
		switch t {
		case msgSetPixelFormat:
			b := make([]byte, 19)
			io.ReadFull(r, b)
			if got := unmarshalPixelFormat(b[3:]); got != RGBX {
				f.t.Errorf("pixel format %+v", got)
			}
		case msgSetEncodings:
			b := make([]byte, 3)
			io.ReadFull(r, b)
			list := make([]byte, 4*int(binary.BigEndian.Uint16(b[1:])))
			io.ReadFull(r, list)
			f.mu.Lock()
			for i := 0; i < len(list); i += 4 {
				f.encodings = append(f.encodings, int32(binary.BigEndian.Uint32(list[i:])))
			}
			f.mu.Unlock()
		case msgSetDesktopSize:
			if f.resize == nil {
				f.t.Errorf("client sent message type %d", t)
				return
			}
			b := make([]byte, 7)
			io.ReadFull(r, b)
			io.ReadFull(r, make([]byte, 16*int(b[5])))
			width, height := int(binary.BigEndian.Uint16(b[1:])), int(binary.BigEndian.Uint16(b[3:]))
			f.mu.Lock()
			f.sizes = append(f.sizes, [2]int{width, height})
			f.mu.Unlock()
			f.resize(conn, width, height)
		case msgFramebufferUpdateRequest:
			b := make([]byte, 9)
			io.ReadFull(r, b)
			f.mu.Lock()
			f.requests = append(f.requests, b[0] != 0)
			f.mu.Unlock()
			if f.updates != nil {
				f.updates(conn, n)
			}
			n++
		default:
			f.t.Errorf("client sent message type %d", t)
			return
		}
	}
}

func rawRect(x, y, w, h int, pixel [4]byte) []byte {
	b := binary.BigEndian.AppendUint16(nil, uint16(x))
	b = binary.BigEndian.AppendUint16(b, uint16(y))
	b = binary.BigEndian.AppendUint16(b, uint16(w))
	b = binary.BigEndian.AppendUint16(b, uint16(h))
	b = binary.BigEndian.AppendUint32(b, uint32(encRaw))
	for range w * h {
		b = append(b, pixel[:]...)
	}
	return b
}

// sizeRect is an ExtendedDesktopSize rectangle with one screen.
func sizeRect(reason, status, w, h int) []byte {
	b := binary.BigEndian.AppendUint16(nil, uint16(reason))
	b = binary.BigEndian.AppendUint16(b, uint16(status))
	b = binary.BigEndian.AppendUint16(b, uint16(w))
	b = binary.BigEndian.AppendUint16(b, uint16(h))
	enc := encExtendedDesktopSize
	b = binary.BigEndian.AppendUint32(b, uint32(enc))
	b = append(b, 1, 0, 0, 0)
	return append(b, make([]byte, 16)...)
}

func update(rects ...[]byte) []byte {
	b := []byte{msgFramebufferUpdate, 0, 0, byte(len(rects))}
	for _, r := range rects {
		b = append(b, r...)
	}
	return b
}

func pixelAt(img Image, x, y int) [4]byte {
	var p [4]byte
	copy(p[:], img.Pix[(y*img.Width+x)*4:])
	return p
}

func waitUntil(t *testing.T, what string, cond func() bool) {
	t.Helper()
	for end := time.Now().Add(3 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		if cond() {
			return
		}
	}
	t.Fatalf("timed out waiting for %s", what)
}

func TestSourceReceivesAndNeverSendsInput(t *testing.T) {
	for _, minor := range []int{3, 7, 8} {
		f := newFakeServer(t, minor, 8, 4)
		red, blue := [4]byte{255, 0, 0, 0}, [4]byte{0, 0, 255, 0}
		f.updates = func(w io.Writer, n int) {
			switch n {
			case 0:
				w.Write(update(rawRect(0, 0, 8, 4, red), rawRect(1, 1, 2, 2, blue)))
			case 1: // CopyRect of the blue square to (5, 2), plus a bell and clipboard text to skip
				cr := binary.BigEndian.AppendUint16(nil, 5)
				cr = binary.BigEndian.AppendUint16(cr, 2)
				cr = binary.BigEndian.AppendUint16(cr, 2)
				cr = binary.BigEndian.AppendUint16(cr, 2)
				cr = binary.BigEndian.AppendUint32(cr, uint32(encCopyRect))
				cr = binary.BigEndian.AppendUint16(cr, 1)
				cr = binary.BigEndian.AppendUint16(cr, 1)
				w.Write([]byte{msgBell, msgServerCutText, 0, 0, 0, 0, 0, 0, 3, 'a', 'b', 'c'})
				w.Write(update(cr))
			}
		}
		go f.serveOne()
		demand := NewDemand()
		demand.Add(1)
		s := &Source{Name: "fake", Addr: f.addr(), Linger: time.Second, Logf: t.Logf}
		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan struct{})
		go func() { s.Run(ctx, demand); close(done) }()
		var got [3][4]byte
		waitUntil(t, "two updates", func() bool {
			f.mu.Lock()
			n := len(f.requests)
			f.mu.Unlock()
			if n < 3 {
				return false
			}
			s.Read(func(img Image, connected bool) {
				got = [3][4]byte{pixelAt(img, 0, 0), pixelAt(img, 1, 1), pixelAt(img, 6, 3)}
			})
			return true
		})
		if want := [3][4]byte{red, blue, blue}; got != want {
			t.Errorf("3.%d: pixels %v, want %v", minor, got, want)
		}
		cancel()
		<-done
		<-f.closed
		f.mu.Lock()
		for _, typ := range f.types {
			if typ != msgSetPixelFormat && typ != msgSetEncodings && typ != msgFramebufferUpdateRequest {
				t.Errorf("3.%d: the client sent message type %d", minor, typ)
			}
		}
		if f.requests[0] || !f.requests[1] {
			t.Errorf("3.%d: requests %v: want a full one, then incremental ones", minor, f.requests)
		}
		f.mu.Unlock()
	}
}

func TestFitSourceAsksForTheSizeOfItsPlace(t *testing.T) {
	f := newFakeServer(t, 8, 8, 4)
	red, blue := [4]byte{255, 0, 0, 0}, [4]byte{0, 0, 255, 0}
	f.updates = func(w io.Writer, n int) {
		if n == 0 { // the server says it takes size requests, then its picture as it is
			w.Write(update(sizeRect(0, 0, 8, 4), rawRect(0, 0, 8, 4, red)))
		}
	}
	f.resize = func(w io.Writer, width, height int) {
		if width < 4 { // too small to draw: refused, the picture stays
			w.Write(update(sizeRect(1, 3, 6, 3)))
			return
		}
		w.Write(update(sizeRect(1, 0, width, height), rawRect(0, 0, width, height, blue)))
	}
	go f.serveOne()
	demand := NewDemand()
	demand.Add(1)
	s := &Source{Name: "board", Addr: f.addr(), Linger: time.Second, Fit: true, Logf: t.Logf}
	s.Want(6, 3) // known before the connection is there
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { s.Run(ctx, demand); close(done) }()
	size := func() (w, h int, p [4]byte) {
		s.Read(func(img Image, connected bool) {
			if w, h = img.Width, img.Height; len(img.Pix) > 0 {
				p = pixelAt(img, 0, 0)
			}
		})
		return
	}
	waitUntil(t, "the picture at the size wanted", func() bool {
		w, h, p := size()
		return w == 6 && h == 3 && p == blue
	})
	s.Want(6, 3) // nothing new: not asked again
	s.Want(2, 2) // refused
	waitUntil(t, "the second request", func() bool {
		f.mu.Lock()
		defer f.mu.Unlock()
		return len(f.sizes) == 2
	})
	s.Want(2, 2)
	time.Sleep(50 * time.Millisecond)
	if w, h, _ := size(); w != 6 || h != 3 {
		t.Errorf("after a refusal the picture is %dx%d, want it as it was", w, h)
	}
	cancel()
	<-done
	<-f.closed
	f.mu.Lock()
	defer f.mu.Unlock()
	if want := [][2]int{{6, 3}, {2, 2}}; !reflect.DeepEqual(f.sizes, want) {
		t.Errorf("sizes asked for %v, want %v", f.sizes, want)
	}
	if !slicesContain(f.encodings, encExtendedDesktopSize) {
		t.Errorf("encodings %v: the extension is not among them", f.encodings)
	}
}

func slicesContain(list []int32, v int32) bool {
	for _, e := range list {
		if e == v {
			return true
		}
	}
	return false
}

// A source without Fit - a game's screen - is never asked for a size: it does not even say it knows how.
func TestSourceWithoutFitNeverAsksForASize(t *testing.T) {
	f := newFakeServer(t, 8, 8, 4)
	f.updates = func(w io.Writer, n int) {
		if n == 0 {
			w.Write(update(rawRect(0, 0, 8, 4, [4]byte{1, 2, 3, 0})))
		}
	}
	go f.serveOne()
	demand := NewDemand()
	demand.Add(1)
	s := &Source{Name: "game", Addr: f.addr(), Linger: time.Second, Logf: t.Logf}
	s.Want(6, 3)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { s.Run(ctx, demand); close(done) }()
	waitUntil(t, "the second request", func() bool {
		f.mu.Lock()
		defer f.mu.Unlock()
		return len(f.requests) >= 2
	})
	s.Want(5, 5)
	time.Sleep(50 * time.Millisecond)
	cancel()
	<-done
	<-f.closed
	f.mu.Lock()
	defer f.mu.Unlock()
	if slicesContain(f.encodings, encExtendedDesktopSize) || len(f.sizes) != 0 {
		t.Errorf("encodings %v, sizes asked %v: want neither the extension nor a request", f.encodings, f.sizes)
	}
	for _, typ := range f.types {
		if typ != msgSetPixelFormat && typ != msgSetEncodings && typ != msgFramebufferUpdateRequest {
			t.Errorf("the client sent message type %d", typ)
		}
	}
}

func TestSourceConnectsOnlyWhileWatched(t *testing.T) {
	f := newFakeServer(t, 8, 4, 4)
	demand := NewDemand()
	s := &Source{Name: "fake", Addr: f.addr(), Linger: 50 * time.Millisecond, Logf: t.Logf}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go s.Run(ctx, demand)
	accepted := make(chan struct{})
	go func() { f.serveOne(); close(accepted) }()
	time.Sleep(100 * time.Millisecond)
	if connected := readConnected(s); connected {
		t.Fatal("connected with nobody watching")
	}
	demand.Add(1)
	waitUntil(t, "connection", func() bool { return readConnected(s) })
	demand.Add(-1)
	select {
	case <-accepted: // the server saw the client leave
	case <-time.After(3 * time.Second):
		t.Fatal("still connected after the last watcher left")
	}
}

func readConnected(s *Source) bool {
	var c bool
	s.Read(func(_ Image, connected bool) { c = connected })
	return c
}

type recorded struct {
	mu     sync.Mutex
	keys   []uint32
	clicks [][2]int
}

func (r *recorded) Key(k uint32) { r.mu.Lock(); r.keys = append(r.keys, k); r.mu.Unlock() }
func (r *recorded) Click(x, y int) {
	r.mu.Lock()
	r.clicks = append(r.clicks, [2]int{x, y})
	r.mu.Unlock()
}

// viewerConn is a test viewer for Server.
type viewerConn struct {
	t *testing.T
	c net.Conn
	r *bufio.Reader
}

func dialViewer(t *testing.T, addr string) (*viewerConn, int, int) {
	c, err := net.Dial("tcp", addr)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.Close() })
	c.SetDeadline(time.Now().Add(5 * time.Second))
	v := &viewerConn{t: t, c: c, r: bufio.NewReader(c)}
	b := make([]byte, 12)
	io.ReadFull(v.r, b)
	if string(b) != "RFB 003.008\n" {
		t.Fatalf("version %q", b)
	}
	c.Write(b)
	n, _ := v.r.ReadByte()
	types := make([]byte, n)
	io.ReadFull(v.r, types)
	c.Write([]byte{secNone})
	var result uint32
	binary.Read(v.r, binary.BigEndian, &result)
	c.Write([]byte{1})
	head := make([]byte, 24)
	io.ReadFull(v.r, head)
	io.ReadFull(v.r, make([]byte, binary.BigEndian.Uint32(head[20:])))
	if result != 0 || !reflect.DeepEqual(types, []byte{secNone}) {
		t.Fatalf("security %v result %d", types, result)
	}
	return v, int(binary.BigEndian.Uint16(head)), int(binary.BigEndian.Uint16(head[2:]))
}

func (v *viewerConn) request(incremental bool, w, h int) {
	b := []byte{msgFramebufferUpdateRequest, boolByte(incremental), 0, 0, 0, 0, 0, 0, 0, 0}
	binary.BigEndian.PutUint16(b[6:], uint16(w))
	binary.BigEndian.PutUint16(b[8:], uint16(h))
	v.c.Write(b)
}

// readUpdate returns the rectangles of one FramebufferUpdate with their pixel data (bpp bytes per pixel).
func (v *viewerConn) readUpdate(bpp int) ([]rect, [][]byte) {
	head := make([]byte, 4)
	if _, err := io.ReadFull(v.r, head); err != nil || head[0] != msgFramebufferUpdate {
		v.t.Fatalf("update header %v: %v", head, err)
	}
	var rects []rect
	var data [][]byte
	for range binary.BigEndian.Uint16(head[2:]) {
		b := make([]byte, 12)
		io.ReadFull(v.r, b)
		r := rect{int(binary.BigEndian.Uint16(b)), int(binary.BigEndian.Uint16(b[2:])),
			int(binary.BigEndian.Uint16(b[4:])), int(binary.BigEndian.Uint16(b[6:]))}
		if enc := int32(binary.BigEndian.Uint32(b[8:])); enc != encRaw {
			v.t.Fatalf("encoding %d", enc)
		}
		d := make([]byte, r.w*r.h*bpp)
		io.ReadFull(v.r, d)
		rects, data = append(rects, r), append(data, d)
	}
	return rects, data
}

func TestServerSendsChangesAndKeepsInputToControls(t *testing.T) {
	canvas := NewCanvas(200, 100)
	canvas.Update(func(img Image) {
		for i := 0; i < len(img.Pix); i += 4 {
			img.Pix[i] = 255 // red
		}
	})
	controls := &recorded{}
	demand := NewDemand()
	s := &Server{Canvas: canvas, Controls: controls, Demand: demand, Name: "test", Logf: t.Logf}
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go s.Serve(l)
	v, w, h := dialViewer(t, l.Addr().String())
	if w != 200 || h != 100 {
		t.Fatalf("size %dx%d", w, h)
	}
	waitUntil(t, "demand", func() bool { active, _ := demand.State(); return active })

	// RGB565, big-endian: red is 0xF800.
	pf := PixelFormat{BitsPerPixel: 16, Depth: 16, BigEndian: true, TrueColour: true, RedMax: 31, GreenMax: 63,
		BlueMax: 31, RedShift: 11, GreenShift: 5, BlueShift: 0}
	v.c.Write(append([]byte{msgSetPixelFormat, 0, 0, 0}, pf.marshal()...))
	v.c.Write([]byte{msgSetEncodings, 0, 0, 2, 0, 0, 0, 1, 0, 0, 0, 0})
	v.request(false, w, h)
	rects, data := v.readUpdate(2)
	if !reflect.DeepEqual(rects, []rect{{0, 0, 200, 100}}) || data[0][0] != 0xF8 || data[0][1] != 0 {
		t.Fatalf("full update %v, first pixel % x", rects, data[0][:2])
	}

	v.request(true, w, h)
	canvas.Update(func(img Image) { img.Pix[(70*200+130)*4+1] = 255 }) // one pixel in block (2, 1)
	rects, _ = v.readUpdate(2)
	if !reflect.DeepEqual(rects, []rect{{128, 64, 64, 36}}) {
		t.Errorf("incremental update %v", rects)
	}

	v.c.Write([]byte{msgKeyEvent, 1, 0, 0, 0, 0, 0, '3'})
	v.c.Write([]byte{msgKeyEvent, 0, 0, 0, 0, 0, 0, '3'})              // release: ignored
	v.c.Write([]byte{msgPointerEvent, 0, 0, 10, 0, 20})                // move
	v.c.Write([]byte{msgPointerEvent, 1, 0, 11, 0, 21})                // press
	v.c.Write([]byte{msgPointerEvent, 1, 0, 12, 0, 22})                // drag
	v.c.Write([]byte{msgClientCutText, 0, 0, 0, 0, 0, 0, 2, 'h', 'i'}) // skipped
	v.request(true, w, h)
	waitUntil(t, "input", func() bool {
		controls.mu.Lock()
		defer controls.mu.Unlock()
		return len(controls.clicks) == 1
	})
	if !reflect.DeepEqual(controls.keys, []uint32{'3'}) || controls.clicks[0] != [2]int{11, 21} {
		t.Errorf("keys %v clicks %v", controls.keys, controls.clicks)
	}
	v.c.Close()
	waitUntil(t, "demand to drop", func() bool { active, _ := demand.State(); return !active })
}

func TestChangedRectsMergesNeighbours(t *testing.T) {
	w, h := 256, 128
	old, cur := make([]byte, w*h*4), make([]byte, w*h*4)
	cur[(0*w+70)*4] = 1    // block (1, 0)
	cur[(10*w+130)*4] = 1  // block (2, 0): merges with the previous
	cur[(100*w+255)*4] = 1 // block (3, 1)
	got := changedRects(old, cur, w, h)
	want := []rect{{64, 0, 128, 64}, {192, 64, 64, 64}}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("got %v, want %v", got, want)
	}
}

func TestCopyRectOverlapping(t *testing.T) {
	img := NewImage(4, 4)
	for i := range 16 {
		img.Pix[i*4] = byte(i)
	}
	copyRect(img, 0, 0, 1, 1, 3, 3) // down and right, overlapping
	var got []byte
	for i := range 16 {
		got = append(got, img.Pix[i*4])
	}
	want := []byte{0, 1, 2, 3, 4, 0, 1, 2, 8, 4, 5, 6, 12, 8, 9, 10}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("got %v, want %v", got, want)
	}
}

// TestIncrementalUpdatesRebuildTheCanvas: a viewer that applies every incremental update over the first full frame
// holds the canvas exactly, at a size that is no multiple of the block size (the grid's 2400x1200), with changes at
// the right and bottom edges, across whole rows of blocks and scattered.
func TestIncrementalUpdatesRebuildTheCanvas(t *testing.T) {
	const width, height = 2400, 1200
	canvas := NewCanvas(width, height)
	demand := NewDemand()
	s := &Server{Canvas: canvas, Demand: demand, Name: "test", Logf: t.Logf}
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go s.Serve(l)
	v, w, h := dialViewer(t, l.Addr().String())
	if w != width || h != height {
		t.Fatalf("size %dx%d", w, h)
	}
	waitUntil(t, "demand", func() bool { active, _ := demand.State(); return active })
	defer func() { // the server logs through t.Logf: it must have let the viewer go before the test ends
		v.c.Close()
		waitUntil(t, "demand to drop", func() bool { active, _ := demand.State(); return !active })
	}()
	frame := make([]byte, width*height*4) // what the viewer has, in the server's own format (RGBX)
	apply := func() []rect {
		v.c.SetDeadline(time.Now().Add(5 * time.Second))
		rects, data := v.readUpdate(4)
		for i, r := range rects {
			if r.x < 0 || r.y < 0 || r.w <= 0 || r.h <= 0 || r.x+r.w > width || r.y+r.h > height {
				t.Fatalf("rectangle %v outside the %dx%d canvas", r, width, height)
			}
			for y := range r.h {
				copy(frame[((r.y+y)*width+r.x)*4:], data[i][y*r.w*4:(y+1)*r.w*4])
			}
		}
		return rects
	}
	same := func(step string) {
		t.Helper()
		canvas.mu.RLock()
		defer canvas.mu.RUnlock()
		for i := range frame {
			if frame[i] != canvas.img.Pix[i] {
				p := i / 4
				t.Fatalf("%s: the viewer's frame differs first at (%d, %d)", step, p%width, p/width)
			}
		}
	}
	set := func(img Image, x, y int, c byte) { img.Pix[(y*width+x)*4] = c; img.Pix[(y*width+x)*4+1] = c ^ 0x5a }

	v.request(false, w, h)
	apply()
	same("full frame")
	rng := rand.New(rand.NewPCG(1, 2))
	steps := []struct {
		name   string
		change func(img Image)
	}{
		{"the last column of pixels", func(img Image) {
			for y := range height {
				set(img, width-1, y, 1)
			}
		}},
		{"the bottom-right pixel", func(img Image) { set(img, width-1, height-1, 2) }},
		{"the right edge's partial block alone", func(img Image) { set(img, width-20, 300, 3) }},
		{"a band across the whole width", func(img Image) {
			for y := 500; y < 560; y++ {
				for x := range width {
					set(img, x, y, 4)
				}
			}
		}},
		{"the bottom row's partial blocks", func(img Image) {
			for x := 0; x < width; x += 7 {
				set(img, x, height-1, 5)
			}
		}},
		{"the whole canvas", func(img Image) {
			for i := 0; i < len(img.Pix); i += 4 {
				img.Pix[i+2] ^= 0xff
			}
		}},
	}
	for i := range 20 {
		n := 1 + rng.IntN(400)
		steps = append(steps, struct {
			name   string
			change func(img Image)
		}{fmt.Sprintf("scattered %d (%d pixels)", i, n), func(img Image) {
			for range n {
				set(img, rng.IntN(width), rng.IntN(height), byte(rng.IntN(256)))
			}
		}})
	}
	for _, st := range steps {
		canvas.Update(st.change)
		v.request(true, w, h)
		if rects := apply(); len(rects) == 0 {
			t.Fatalf("%s: an empty update", st.name)
		}
		same(st.name)
	}
}

func TestChangedRectsReachesTheRightEdge(t *testing.T) {
	w, h := 200, 100 // no multiple of blockSize: the last block column is 8 wide, the last row 36 high
	old, cur := make([]byte, w*h*4), make([]byte, w*h*4)
	cur[(99*w+199)*4] = 1 // the bottom-right pixel, block (3, 1)
	cur[(0*w+150)*4] = 1  // block (2, 0), a run to the edge with block (3, 0)
	cur[(0*w+195)*4] = 1
	got := changedRects(old, cur, w, h)
	want := []rect{{128, 0, 72, 64}, {192, 64, 8, 36}}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("got %v, want %v", got, want)
	}
}
