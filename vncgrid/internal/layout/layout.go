// Package layout decides where each source goes on the canvas. It is pure: the same parameters give the same
// rectangles, and nothing here knows about pixels or the network.
package layout

import "fmt"

type Rect struct{ X, Y, W, H int }

func (r Rect) Contains(x, y int) bool { return x >= r.X && x < r.X+r.W && y >= r.Y && y < r.Y+r.H }

// Mode is how the tiles share the canvas.
type Mode int

const (
	Grid  Mode = iota // all tiles the same size
	Focus             // one tile takes Ratio of the canvas; the others share the rest in a grid of their own
)

func (m Mode) String() string {
	if m == Focus {
		return "focus"
	}
	return "grid"
}

func ParseMode(s string) (Mode, error) {
	switch s {
	case "grid":
		return Grid, nil
	case "focus":
		return Focus, nil
	}
	return Grid, fmt.Errorf("layout %q: want grid or focus", s)
}

// Edge is a side of the canvas.
type Edge int

const (
	Left Edge = iota
	Right
	Top
	Bottom
)

func (e Edge) String() string { return [...]string{"left", "right", "top", "bottom"}[e] }

func ParseEdge(s string) (Edge, error) {
	for e := Left; e <= Bottom; e++ {
		if e.String() == s {
			return e, nil
		}
	}
	return Left, fmt.Errorf("edge %q: want left, right, top or bottom", s)
}

func (e Edge) horizontal() bool { return e == Left || e == Right }

// Pin is a source shown at a fixed place along one edge, outside the tiles: Size is the strip's width (Left, Right)
// or height (Top, Bottom). Pins take their strips in order, before the tiles get what is left.
type Pin struct {
	Edge Edge
	Size int
}

type Params struct {
	Width, Height    int     // the canvas
	AspectW, AspectH int     // the shape the tiles' pictures have (e.g. 4:3); chooses between grids
	Mode             Mode    //
	Focus            int     // the index of the focused tile (Focus mode)
	Ratio            float64 // the focused tile's share of the width (Side Left/Right) or height (Top/Bottom)
	Side             Edge    // where the other tiles go in Focus mode
	Gap              int     // pixels between neighbouring rectangles
}

// Layout holds one rectangle per tile (same order as the sources) and one per pin.
type Layout struct {
	Tiles []Rect
	Pins  []Rect
}

// Compute places n tiles and the pins on the canvas.
func Compute(n int, pins []Pin, p Params) Layout {
	area := Rect{0, 0, p.Width, p.Height}
	var out Layout
	for _, pin := range pins {
		var strip Rect
		strip, area = split(area, pin.Edge, pin.Size)
		out.Pins = append(out.Pins, inset(strip, p.Gap))
	}
	out.Tiles = make([]Rect, n)
	if n == 0 {
		return out
	}
	if p.Mode == Grid || n == 1 || p.Focus < 0 || p.Focus >= n {
		for i, r := range grid(n, area, p.AspectW, p.AspectH) {
			out.Tiles[i] = inset(r, p.Gap)
		}
		return out
	}
	size := area.H
	if p.Side.horizontal() {
		size = area.W
	}
	focusSize := int(float64(size)*p.Ratio + 0.5)
	// The focused tile takes the edge opposite Side; the others get the strip along Side.
	side, focus := split(area, p.Side, size-focusSize)
	out.Tiles[p.Focus] = inset(focus, p.Gap)
	cells := grid(n-1, side, p.AspectW, p.AspectH)
	for i, j := 0, 0; i < n; i++ {
		if i != p.Focus {
			out.Tiles[i] = inset(cells[j], p.Gap)
			j++
		}
	}
	return out
}

// At returns the index of the tile at (x, y), or -1.
func (l Layout) At(x, y int) int {
	for i, r := range l.Tiles {
		if r.Contains(x, y) {
			return i
		}
	}
	return -1
}

// split cuts a strip of the given size off area's edge and returns the strip and what remains.
func split(area Rect, edge Edge, size int) (Rect, Rect) {
	if edge.horizontal() {
		size = max(0, min(size, area.W))
	} else {
		size = max(0, min(size, area.H))
	}
	switch edge {
	case Left:
		return Rect{area.X, area.Y, size, area.H}, Rect{area.X + size, area.Y, area.W - size, area.H}
	case Right:
		return Rect{area.X + area.W - size, area.Y, size, area.H}, Rect{area.X, area.Y, area.W - size, area.H}
	case Top:
		return Rect{area.X, area.Y, area.W, size}, Rect{area.X, area.Y + size, area.W, area.H - size}
	default:
		return Rect{area.X, area.Y + area.H - size, area.W, size}, Rect{area.X, area.Y, area.W, area.H - size}
	}
}

// grid divides area into cells for n tiles, row by row, choosing the number of columns that gives each picture
// (of shape aw:ah, scaled to fit its cell) the most room. On a tie the squarer grid wins, then the one with fewer
// empty cells.
func grid(n int, area Rect, aw, ah int) []Rect {
	if n == 0 {
		return nil
	}
	if aw <= 0 || ah <= 0 {
		aw, ah = 4, 3
	}
	bestCols, bestFit, bestSkew, bestEmpty := 0, -1, 0, 0
	for cols := 1; cols <= n; cols++ {
		rows := (n + cols - 1) / cols
		fit := min(area.W/cols, area.H/rows*aw/ah) // the width a picture gets
		skew := abs(cols - rows)
		empty := cols*rows - n
		better := fit > bestFit ||
			fit == bestFit && (skew < bestSkew || skew == bestSkew && empty < bestEmpty)
		if better {
			bestCols, bestFit, bestSkew, bestEmpty = cols, fit, skew, empty
		}
	}
	cols := bestCols
	rows := (n + cols - 1) / cols
	cells := make([]Rect, n)
	for i := range cells {
		c, r := i%cols, i/cols
		x0, x1 := area.X+area.W*c/cols, area.X+area.W*(c+1)/cols
		y0, y1 := area.Y+area.H*r/rows, area.Y+area.H*(r+1)/rows
		cells[i] = Rect{x0, y0, x1 - x0, y1 - y0}
	}
	return cells
}

func inset(r Rect, gap int) Rect {
	a, b := gap/2, gap-gap/2
	if r.W <= gap || r.H <= gap {
		return r
	}
	return Rect{r.X + a, r.Y + a, r.W - a - b, r.H - a - b}
}

func abs(v int) int {
	if v < 0 {
		return -v
	}
	return v
}
