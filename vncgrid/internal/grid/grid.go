// Package grid composes the sources' pictures onto the canvas according to the layout, and turns viewer input into
// layout changes (it implements rfb.Controls). Viewer input ends here: nothing in this package can reach a source's
// server.
package grid

import (
	"context"
	"log"
	"sync"
	"time"

	"github.com/arvidma/civ2bot-public/vncgrid/internal/layout"
	"github.com/arvidma/civ2bot-public/vncgrid/internal/rfb"
)

// Pinned is a source shown in a strip along an edge, at its own size (shrunk only if the strip is too small).
type Pinned struct {
	Source *rfb.Source
	Pin    layout.Pin
}

// The focused tile's share can be changed at run time within these bounds.
const (
	MinRatio  = 0.2
	MaxRatio  = 0.9
	RatioStep = 0.05
)

var (
	background = [3]byte{16, 16, 16}
	noSignal   = [3]byte{48, 48, 48}
	numberInk  = [3]byte{255, 255, 255}
	numberBack = [3]byte{0, 0, 0}
)

type Grid struct {
	Canvas  *rfb.Canvas
	Tiles   []*rfb.Source
	Pins    []Pinned
	Numbers bool // draw each tile's number (the key that focuses it) in its corner
	Logf    func(format string, args ...any)

	mu      sync.Mutex
	params  layout.Params
	layout  layout.Layout
	version uint64 // changes with every layout change
	wake    chan struct{}
}

func New(canvas *rfb.Canvas, tiles []*rfb.Source, pins []Pinned, p layout.Params) *Grid {
	p.Width, p.Height = canvas.Size()
	p.Ratio = clampRatio(p.Ratio)
	g := &Grid{Canvas: canvas, Tiles: tiles, Pins: pins, Numbers: true, params: p, wake: make(chan struct{}, 1)}
	g.relayout()
	return g
}

func (g *Grid) logf(format string, args ...any) {
	if g.Logf != nil {
		g.Logf(format, args...)
	} else {
		log.Printf(format, args...)
	}
}

// Params returns the current layout parameters.
func (g *Grid) Params() layout.Params {
	g.mu.Lock()
	defer g.mu.Unlock()
	return g.params
}

// relayout recomputes the rectangles; g.mu must be held (or g not yet shared).
func (g *Grid) relayout() {
	pins := make([]layout.Pin, len(g.Pins))
	for i, p := range g.Pins {
		pins[i] = p.Pin
	}
	g.layout = layout.Compute(len(g.Tiles), pins, g.params)
	g.version++
}

// change applies f to the layout parameters and redraws if anything changed.
func (g *Grid) change(f func(p *layout.Params)) {
	g.mu.Lock()
	before := g.params
	f(&g.params)
	g.params.Ratio = clampRatio(g.params.Ratio)
	p := g.params
	changed := p != before
	if changed {
		g.relayout()
	}
	g.mu.Unlock()
	if !changed {
		return
	}
	if p.Mode == layout.Focus {
		g.logf("layout: focus on %d (%s), ratio %.2f, side %s", p.Focus+1, g.Tiles[p.Focus].Name, p.Ratio, p.Side)
	} else {
		g.logf("layout: grid (focus ratio %.2f)", p.Ratio)
	}
	select {
	case g.wake <- struct{}{}:
	default:
	}
}

func clampRatio(r float64) float64 {
	r = float64(int(r*100+0.5)) / 100 // keep repeated steps from drifting
	return max(MinRatio, min(MaxRatio, r))
}

// X keysyms used as commands.
const (
	keyTab         = 0xff09
	keyEscape      = 0xff1b
	keyKPAdd       = 0xffab
	keyKPSubtract  = 0xffad
	keyKP0, keyKP9 = 0xffb0, 0xffb9
)

// Key: 1-9 focus that tile (again: back to the grid), Tab toggles grid/focus, 0 or Escape the grid, + and - change
// the focused tile's share.
func (g *Grid) Key(keysym uint32) {
	switch {
	case keysym >= '1' && keysym <= '9':
		g.focus(int(keysym - '1'))
	case keysym > keyKP0 && keysym <= keyKP9:
		g.focus(int(keysym - keyKP0 - 1))
	case keysym == '0' || keysym == keyKP0 || keysym == keyEscape:
		g.change(func(p *layout.Params) { p.Mode = layout.Grid })
	case keysym == keyTab:
		g.change(func(p *layout.Params) {
			if p.Mode == layout.Grid {
				p.Mode = layout.Focus
			} else {
				p.Mode = layout.Grid
			}
		})
	case keysym == '+' || keysym == '=' || keysym == keyKPAdd:
		g.change(func(p *layout.Params) { p.Ratio += RatioStep })
	case keysym == '-' || keysym == keyKPSubtract:
		g.change(func(p *layout.Params) { p.Ratio -= RatioStep })
	}
}

// Click on a tile focuses it; a click on the focused tile goes back to the grid.
func (g *Grid) Click(x, y int) {
	g.mu.Lock()
	i := g.layout.At(x, y)
	g.mu.Unlock()
	if i >= 0 {
		g.focus(i)
	}
}

// focus focuses tile i, or goes back to the grid if it already has the focus.
func (g *Grid) focus(i int) {
	if i < 0 || i >= len(g.Tiles) {
		return
	}
	g.change(func(p *layout.Params) {
		if p.Mode == layout.Focus && p.Focus == i {
			p.Mode = layout.Grid
			return
		}
		p.Mode, p.Focus = layout.Focus, i
	})
}

// Run redraws what changed, at most once per interval, until ctx ends.
func (g *Grid) Run(ctx context.Context, interval time.Duration) {
	sources := make([]*rfb.Source, 0, len(g.Tiles)+len(g.Pins))
	sources = append(sources, g.Tiles...)
	for _, p := range g.Pins {
		sources = append(sources, p.Source)
	}
	drawn := make([]uint64, len(sources))
	var drawnVersion uint64
	tick := time.NewTicker(interval)
	defer tick.Stop()
	for {
		g.mu.Lock()
		l, version := g.layout, g.version
		g.mu.Unlock()
		for i, t := range g.Tiles {
			t.Want(l.Tiles[i].W, l.Tiles[i].H) // a source that draws to fit is told its place's size; others ignore it
		}
		all := version != drawnVersion
		var todo []int
		for i, s := range sources {
			if all || s.Generation() != drawn[i] {
				todo = append(todo, i)
			}
		}
		if len(todo) > 0 {
			g.Canvas.Update(func(img rfb.Image) {
				if all {
					fill(img, layout.Rect{W: img.Width, H: img.Height}, background)
				}
				for _, i := range todo {
					var r layout.Rect
					upscale := i < len(g.Tiles)
					if upscale {
						r = l.Tiles[i]
					} else {
						r = l.Pins[i-len(g.Tiles)]
					}
					drawn[i] = sources[i].Read(func(src rfb.Image, connected bool) {
						if connected {
							fill(img, r, [3]byte{})
							drawScaled(img, r, src, upscale)
						} else {
							fill(img, r, noSignal)
						}
					})
					if upscale && g.Numbers {
						drawNumber(img, r, i+1)
					}
				}
			})
			drawnVersion = version
		}
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		case <-g.wake:
		}
	}
}

func fill(img rfb.Image, r layout.Rect, c [3]byte) {
	for y := r.Y; y < r.Y+r.H; y++ {
		row := img.Pix[(y*img.Width+r.X)*4 : (y*img.Width+r.X+r.W)*4]
		for i := 0; i < len(row); i += 4 {
			row[i], row[i+1], row[i+2], row[i+3] = c[0], c[1], c[2], 255
		}
	}
}

// fit returns the largest size with src's shape that fits in the box (never larger than src unless upscale).
func fit(sw, sh, bw, bh int, upscale bool) (int, int) {
	if !upscale && sw <= bw && sh <= bh {
		return sw, sh
	}
	if sw*bh > sh*bw { // wider than the box
		return bw, max(1, sh*bw/sw)
	}
	return max(1, sw*bh/sh), bh
}

// drawScaled draws src centred in r, scaled to fit: by averaging when it shrinks (so text stays legible) and by
// repeating pixels when it grows. A source of exactly r's size (one that draws to fit) is copied as it is.
func drawScaled(dst rfb.Image, r layout.Rect, src rfb.Image, upscale bool) {
	if r.W <= 0 || r.H <= 0 || src.Width == 0 || src.Height == 0 {
		return
	}
	w, h := fit(src.Width, src.Height, r.W, r.H, upscale)
	ox, oy := r.X+(r.W-w)/2, r.Y+(r.H-h)/2
	// Source column range for each destination column: [x0[i], x1[i]).
	x0, x1 := make([]int, w), make([]int, w)
	for i := range w {
		x0[i], x1[i] = i*src.Width/w, max((i+1)*src.Width/w, i*src.Width/w+1)
	}
	sums := make([]uint32, 3*w)
	for y := range h {
		sy0, sy1 := y*src.Height/h, max((y+1)*src.Height/h, y*src.Height/h+1)
		clear(sums)
		for sy := sy0; sy < sy1; sy++ {
			row := src.Pix[sy*src.Width*4 : (sy+1)*src.Width*4]
			for i := range w {
				for sx := x0[i]; sx < x1[i]; sx++ {
					p := row[sx*4 : sx*4+3]
					sums[3*i] += uint32(p[0])
					sums[3*i+1] += uint32(p[1])
					sums[3*i+2] += uint32(p[2])
				}
			}
		}
		out := dst.Pix[((oy+y)*dst.Width+ox)*4:]
		for i := range w {
			n := uint32((x1[i] - x0[i]) * (sy1 - sy0))
			out[4*i] = byte((sums[3*i] + n/2) / n)
			out[4*i+1] = byte((sums[3*i+1] + n/2) / n)
			out[4*i+2] = byte((sums[3*i+2] + n/2) / n)
			out[4*i+3] = 255
		}
	}
}

// digits is a 3x5 pixel font for 0-9, one row of three bits per line, top row first.
var digits = [10][5]uint8{
	{7, 5, 5, 5, 7}, {2, 6, 2, 2, 7}, {7, 1, 7, 4, 7}, {7, 1, 7, 1, 7}, {5, 5, 7, 1, 1},
	{7, 4, 7, 1, 7}, {7, 4, 7, 5, 7}, {7, 1, 1, 1, 1}, {7, 5, 7, 5, 7}, {7, 5, 7, 1, 7},
}

// drawNumber marks the tile's top-left corner with its number, which is also the key that focuses it.
func drawNumber(img rfb.Image, r layout.Rect, n int) {
	const scale, pad = 3, 3
	text := []int{n % 10}
	if n >= 10 {
		text = []int{n / 10, n % 10}
	}
	box := layout.Rect{X: r.X, Y: r.Y, W: pad*2 + len(text)*4*scale - scale, H: pad*2 + 5*scale}
	if box.W > r.W || box.H > r.H {
		return
	}
	fill(img, box, numberBack)
	for k, d := range text {
		for row, bits := range digits[d] {
			for col := range 3 {
				if bits&(4>>col) != 0 {
					fill(img, layout.Rect{X: box.X + pad + (k*4+col)*scale, Y: box.Y + pad + row*scale, W: scale, H: scale}, numberInk)
				}
			}
		}
	}
}
