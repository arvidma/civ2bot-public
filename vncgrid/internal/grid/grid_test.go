package grid

import (
	"testing"

	"github.com/arvidma/civ2bot-public/vncgrid/internal/layout"
	"github.com/arvidma/civ2bot-public/vncgrid/internal/rfb"
)

func newGrid(n int) *Grid {
	tiles := make([]*rfb.Source, n)
	for i := range tiles {
		tiles[i] = &rfb.Source{Name: string(rune('a' + i))}
	}
	g := New(rfb.NewCanvas(1920, 1080), tiles, nil,
		layout.Params{AspectW: 4, AspectH: 3, Ratio: 0.5, Side: layout.Right})
	g.Logf = func(string, ...any) {}
	return g
}

func TestKeysChangeTheLayout(t *testing.T) {
	g := newGrid(3)
	steps := []struct {
		key   uint32
		mode  layout.Mode
		focus int
		ratio float64
	}{
		{'2', layout.Focus, 1, 0.5},
		{'+', layout.Focus, 1, 0.55},
		{0xffab, layout.Focus, 1, 0.6}, // keypad +
		{'2', layout.Grid, 1, 0.6},     // the focused tile's key again: back to the grid
		{0xff09, layout.Focus, 1, 0.6}, // Tab
		{0xffb3, layout.Focus, 2, 0.6}, // keypad 3
		{'9', layout.Focus, 2, 0.6},    // no ninth tile
		{'-', layout.Focus, 2, 0.55},   //
		{0xff1b, layout.Grid, 2, 0.55}, // Escape
		{'x', layout.Grid, 2, 0.55},    // not a command
	}
	for i, s := range steps {
		g.Key(s.key)
		p := g.Params()
		if p.Mode != s.mode || p.Focus != s.focus || p.Ratio != s.ratio {
			t.Errorf("step %d (key %#x): %v focus %d ratio %.2f", i, s.key, p.Mode, p.Focus, p.Ratio)
		}
	}
}

func TestRatioStaysWithinBounds(t *testing.T) {
	g := newGrid(2)
	for range 30 {
		g.Key('+')
	}
	if r := g.Params().Ratio; r != MaxRatio {
		t.Errorf("ratio %.2f", r)
	}
	for range 30 {
		g.Key('-')
	}
	if r := g.Params().Ratio; r != MinRatio {
		t.Errorf("ratio %.2f", r)
	}
}

func TestClickFocusesAndUnfocuses(t *testing.T) {
	g := newGrid(2)
	g.Click(1500, 500) // the right-hand tile
	if p := g.Params(); p.Mode != layout.Focus || p.Focus != 1 {
		t.Fatalf("after click: %v focus %d", p.Mode, p.Focus)
	}
	g.Click(100, 500) // the focused tile is now on the left
	if p := g.Params(); p.Mode != layout.Grid {
		t.Fatalf("after second click: %v", p.Mode)
	}
}

func TestDrawScaledAveragesWhenShrinking(t *testing.T) {
	src := rfb.NewImage(4, 2)
	for x := range 4 { // columns: white, black, white, black
		for y := range 2 {
			if x%2 == 0 {
				copy(src.Pix[(y*4+x)*4:], []byte{255, 255, 255})
			}
		}
	}
	dst := rfb.NewImage(2, 1)
	drawScaled(dst, layout.Rect{W: 2, H: 1}, src, true)
	if dst.Pix[0] != 128 || dst.Pix[4] != 128 {
		t.Errorf("pixels %v", dst.Pix)
	}
}

func TestFit(t *testing.T) {
	cases := []struct {
		sw, sh, bw, bh int
		up             bool
		w, h           int
	}{
		{1280, 960, 960, 1080, true, 960, 720},
		{1280, 960, 1920, 540, true, 720, 540},
		{400, 300, 800, 800, false, 400, 300}, // a pin keeps its own size
		{400, 300, 200, 800, false, 200, 150}, // ... unless the strip is too small
		{400, 300, 800, 800, true, 800, 600},
	}
	for _, c := range cases {
		if w, h := fit(c.sw, c.sh, c.bw, c.bh, c.up); w != c.w || h != c.h {
			t.Errorf("fit(%v) = %dx%d", c, w, h)
		}
	}
}
