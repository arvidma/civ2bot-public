// vncgrid watches several VNC servers and shows them as one: a grid of tiles, served over VNC (and to noVNC in a
// browser over WebSocket).
//
// Viewers can change the layout - click a tile or press 1-9 to focus it, Tab to switch between grid and focus, 0 or
// Escape for the grid, + and - to change the focused tile's share - and nothing else: vncgrid never sends input to
// the servers it watches.
//
//	vncgrid --source game1=game1:5900 --source game2=game2:5900 --pin status=scoreboard:5900,right,400
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/arvidma/civ2bot-public/vncgrid/internal/grid"
	"github.com/arvidma/civ2bot-public/vncgrid/internal/layout"
	"github.com/arvidma/civ2bot-public/vncgrid/internal/rfb"
	"github.com/arvidma/civ2bot-public/vncgrid/internal/ws"
)

type listFlag []string

func (l *listFlag) String() string     { return strings.Join(*l, " ") }
func (l *listFlag) Set(v string) error { *l = append(*l, v); return nil }

// parseTile reads a -source: "[NAME=]HOST:PORT", with ",fit" after it for a source that is asked to draw its picture
// at the size of its tile.
func parseTile(spec string) (name, addr string, fit bool, err error) {
	base, fit := strings.CutSuffix(spec, ",fit")
	name, addr, err = parseSource(base)
	if err != nil || strings.Contains(base, ",") {
		err = fmt.Errorf("source %q: want [NAME=]HOST:PORT[,fit]", spec)
	}
	return name, addr, fit, err
}

// parseSource reads "[NAME=]HOST:PORT"; the name defaults to the host.
func parseSource(spec string) (string, string, error) {
	name, addr, named := strings.Cut(spec, "=")
	if !named {
		addr = spec
	}
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return "", "", fmt.Errorf("source %q: want [NAME=]HOST:PORT", spec)
	}
	if !named {
		name = host
	}
	return name, addr, nil
}

// parsePin reads "[NAME=]HOST:PORT,EDGE,SIZE".
func parsePin(spec string) (string, string, layout.Pin, error) {
	parts := strings.Split(spec, ",")
	if len(parts) != 3 {
		return "", "", layout.Pin{}, fmt.Errorf("pin %q: want [NAME=]HOST:PORT,EDGE,SIZE", spec)
	}
	name, addr, err := parseSource(parts[0])
	if err != nil {
		return "", "", layout.Pin{}, err
	}
	edge, err := layout.ParseEdge(parts[1])
	if err != nil {
		return "", "", layout.Pin{}, err
	}
	size, err := strconv.Atoi(parts[2])
	if err != nil || size <= 0 {
		return "", "", layout.Pin{}, fmt.Errorf("pin %q: size must be a positive number of pixels", spec)
	}
	return name, addr, layout.Pin{Edge: edge, Size: size}, nil
}

// parseSize reads "WxH" (also "W:H" for aspects).
func parseSize(s string) (int, int, error) {
	a, b, ok := strings.Cut(strings.ReplaceAll(s, ":", "x"), "x")
	w, err1 := strconv.Atoi(a)
	h, err2 := strconv.Atoi(b)
	if !ok || err1 != nil || err2 != nil || w <= 0 || h <= 0 {
		return 0, 0, fmt.Errorf("%q: want WIDTHxHEIGHT", s)
	}
	return w, h, nil
}

func main() {
	log.SetFlags(log.Ltime)
	if err := run(); err != nil {
		log.Fatal(err)
	}
}

func run() error {
	var sources, pins listFlag
	flag.Var(&sources, "source", "a VNC server to show as a tile: [NAME=]HOST:PORT[,fit] (repeat; the order gives the tiles' numbers; fit: a server that draws its own picture is asked for one of its tile's size)")
	flag.Var(&pins, "pin", "a VNC server shown at its own size along an edge: [NAME=]HOST:PORT,EDGE,SIZE (EDGE left/right/top/bottom, SIZE the strip's width or height)")
	listen := flag.String("listen", ":5900", "address for VNC viewers")
	httpAddr := flag.String("http", ":6080", "address for noVNC (WebSocket at /websockify and the files in -web); empty: off")
	web := flag.String("web", "/web", "directory with noVNC's files; empty or missing: WebSocket only")
	size := flag.String("size", "1920x1080", "the canvas")
	aspect := flag.String("aspect", "4:3", "the shape of the sources' pictures, used to choose the grid")
	mode := flag.String("layout", "grid", "layout at start: grid or focus")
	focus := flag.Int("focus", 1, "the focused tile at start (1 = the first -source)")
	ratio := flag.Float64("focus-ratio", 0.5, fmt.Sprintf("the focused tile's share of the canvas (%.2f-%.2f; + and - change it)", grid.MinRatio, grid.MaxRatio))
	side := flag.String("side", "right", "where the other tiles go in focus layout: left, right, top or bottom")
	gap := flag.Int("gap", 4, "pixels between tiles")
	fps := flag.Float64("fps", 5, "the most frames per second asked of each source and drawn on the canvas")
	linger := flag.Duration("linger", 10*time.Second, "how long to stay connected to the sources after the last viewer left")
	numbers := flag.Bool("numbers", true, "show each tile's number (its key) in its corner")
	anyOrigin := flag.Bool("any-origin", false, "accept WebSocket connections from pages served elsewhere")
	name := flag.String("name", "vncgrid", "the desktop name viewers show")
	flag.Parse()
	if len(sources) == 0 {
		return errors.New("no -source given")
	}
	width, height, err := parseSize(*size)
	if err != nil {
		return fmt.Errorf("-size %w", err)
	}
	if width > rfb.MaxDimension || height > rfb.MaxDimension {
		return fmt.Errorf("-size larger than %d", rfb.MaxDimension)
	}
	aw, ah, err := parseSize(*aspect)
	if err != nil {
		return fmt.Errorf("-aspect %w", err)
	}
	m, err := layout.ParseMode(*mode)
	if err != nil {
		return err
	}
	sideEdge, err := layout.ParseEdge(*side)
	if err != nil {
		return err
	}
	if *focus < 1 || *focus > len(sources) {
		return fmt.Errorf("-focus %d: there are %d sources", *focus, len(sources))
	}
	if *fps <= 0 {
		return errors.New("-fps must be positive")
	}
	interval := time.Duration(float64(time.Second) / *fps)

	demand := rfb.NewDemand()
	newSource := func(name, addr string) *rfb.Source {
		return &rfb.Source{Name: name, Addr: addr, MinInterval: interval, Linger: *linger}
	}
	var tiles []*rfb.Source
	for _, spec := range sources {
		n, addr, fit, err := parseTile(spec)
		if err != nil {
			return err
		}
		tile := newSource(n, addr)
		tile.Fit = fit
		tiles = append(tiles, tile)
	}
	var pinned []grid.Pinned
	for _, spec := range pins {
		n, addr, pin, err := parsePin(spec)
		if err != nil {
			return err
		}
		pinned = append(pinned, grid.Pinned{Source: newSource(n, addr), Pin: pin})
	}

	canvas := rfb.NewCanvas(width, height)
	g := grid.New(canvas, tiles, pinned, layout.Params{AspectW: aw, AspectH: ah, Mode: m, Focus: *focus - 1,
		Ratio: *ratio, Side: sideEdge, Gap: *gap})
	g.Numbers = *numbers
	server := &rfb.Server{Canvas: canvas, Controls: g, Demand: demand, Name: *name}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	for _, s := range tiles {
		go s.Run(ctx, demand)
	}
	for _, p := range pinned {
		go p.Source.Run(ctx, demand)
	}
	go g.Run(ctx, interval)

	l, err := net.Listen("tcp", *listen)
	if err != nil {
		return err
	}
	go func() { <-ctx.Done(); l.Close() }()
	errs := make(chan error, 2)
	go func() { errs <- server.Serve(l) }()
	log.Printf("VNC on %s: %d tiles, %d pins, canvas %dx%d", *listen, len(tiles), len(pinned), width, height)

	if *httpAddr != "" {
		hs := &http.Server{Addr: *httpAddr, Handler: httpHandler(server, *web, *anyOrigin), ReadHeaderTimeout: 10 * time.Second}
		go func() { <-ctx.Done(); hs.Close() }()
		go func() { errs <- hs.ListenAndServe() }()
		log.Printf("noVNC on %s", *httpAddr)
	}
	select {
	case <-ctx.Done():
		return nil
	case err := <-errs:
		if ctx.Err() != nil {
			return nil
		}
		return err
	}
}

func httpHandler(server *rfb.Server, web string, anyOrigin bool) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/websockify", func(w http.ResponseWriter, r *http.Request) {
		if !anyOrigin && !ws.SameOrigin(r) {
			http.Error(w, "cross-origin WebSocket refused", http.StatusForbidden)
			return
		}
		conn, err := ws.Upgrade(w, r)
		if err != nil {
			log.Printf("websocket %s: %v", r.RemoteAddr, err)
			return
		}
		server.ServeConn(conn, r.RemoteAddr+" (websocket)")
	})
	if info, err := os.Stat(web); web != "" && err == nil && info.IsDir() {
		files := http.FileServer(http.Dir(web))
		mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/" {
				http.Redirect(w, r, "/vnc.html?autoconnect=true&reconnect=true&resize=scale&path=websockify", http.StatusFound)
				return
			}
			files.ServeHTTP(w, r)
		})
	}
	return mux
}
