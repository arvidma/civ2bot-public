package layout

import (
	"reflect"
	"testing"
)

func params(mode Mode) Params {
	return Params{Width: 1920, Height: 1080, AspectW: 4, AspectH: 3, Mode: mode, Ratio: 0.5, Side: Right}
}

// shape returns the grid's columns and rows from the cells' distinct x and y positions.
func shape(cells []Rect) (int, int) {
	xs, ys := map[int]bool{}, map[int]bool{}
	for _, c := range cells {
		xs[c.X], ys[c.Y] = true, true
	}
	return len(xs), len(ys)
}

func TestGridPicksTheLargestPictures(t *testing.T) {
	for _, tc := range []struct{ n, cols, rows int }{{1, 1, 1}, {2, 2, 1}, {3, 2, 2}, {4, 2, 2}, {5, 3, 2}, {7, 3, 3}} {
		l := Compute(tc.n, nil, params(Grid))
		if c, r := shape(l.Tiles); c != tc.cols || r != tc.rows {
			t.Errorf("%d tiles: %dx%d, want %dx%d", tc.n, c, r, tc.cols, tc.rows)
		}
	}
}

// The focused tile takes half the canvas; the others share the other half: 2x1 for three tiles, 2x2 for four or five.
func TestFocusSideGrid(t *testing.T) {
	for _, tc := range []struct{ n, cols, rows int }{{2, 1, 1}, {3, 1, 2}, {4, 2, 2}, {5, 2, 2}, {6, 2, 3}, {7, 2, 3}} {
		p := params(Focus)
		p.Focus = 1
		l := Compute(tc.n, nil, p)
		if got := l.Tiles[1]; got != (Rect{0, 0, 960, 1080}) {
			t.Errorf("%d tiles: focus at %v", tc.n, got)
		}
		others := append(append([]Rect{}, l.Tiles[:1]...), l.Tiles[2:]...)
		for _, r := range others {
			if r.X < 960 {
				t.Errorf("%d tiles: %v overlaps the focused tile", tc.n, r)
			}
		}
		if c, r := shape(others); c != tc.cols || r != tc.rows {
			t.Errorf("%d tiles: side grid %dx%d, want %dx%d", tc.n, c, r, tc.cols, tc.rows)
		}
	}
}

func TestFocusRatioAndSide(t *testing.T) {
	p := params(Focus)
	p.Ratio, p.Side = 0.75, Bottom
	l := Compute(3, nil, p)
	if l.Tiles[0] != (Rect{0, 0, 1920, 810}) {
		t.Errorf("focus %v", l.Tiles[0])
	}
	if l.Tiles[1].Y != 810 || l.Tiles[2].Y != 810 || l.Tiles[1].H != 270 {
		t.Errorf("others %v %v", l.Tiles[1], l.Tiles[2])
	}
}

func TestSingleTileFillsTheAreaInEitherMode(t *testing.T) {
	for _, m := range []Mode{Grid, Focus} {
		if l := Compute(1, nil, params(m)); l.Tiles[0] != (Rect{0, 0, 1920, 1080}) {
			t.Errorf("%v: %v", m, l.Tiles[0])
		}
	}
}

func TestPinsTakeTheirStripsFirst(t *testing.T) {
	l := Compute(2, []Pin{{Right, 320}, {Top, 40}}, params(Grid))
	want := []Rect{{1600, 0, 320, 1080}, {0, 0, 1600, 40}}
	if !reflect.DeepEqual(l.Pins, want) {
		t.Errorf("pins %v, want %v", l.Pins, want)
	}
	for _, r := range l.Tiles {
		if r.X+r.W > 1600 || r.Y < 40 {
			t.Errorf("tile %v overlaps a pin", r)
		}
	}
}

func TestGapAndAt(t *testing.T) {
	p := params(Grid)
	p.Gap = 4
	l := Compute(2, nil, p)
	if l.Tiles[0] != (Rect{2, 2, 956, 1076}) || l.Tiles[1] != (Rect{962, 2, 956, 1076}) {
		t.Errorf("tiles %v", l.Tiles)
	}
	if l.At(100, 100) != 0 || l.At(1000, 100) != 1 || l.At(959, 100) != -1 {
		t.Errorf("At")
	}
}

func TestNoTilesAndBadFocus(t *testing.T) {
	if l := Compute(0, nil, params(Grid)); len(l.Tiles) != 0 {
		t.Errorf("tiles %v", l.Tiles)
	}
	p := params(Focus)
	p.Focus = 9 // out of range: fall back to the grid
	if l := Compute(2, nil, p); l.Tiles[0].W != 960 || l.Tiles[1].W != 960 {
		t.Errorf("tiles %v", l.Tiles)
	}
}
