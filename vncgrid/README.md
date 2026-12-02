# vncgrid

Watches several VNC servers and shows them as one: a grid of tiles, served over VNC and to noVNC in a browser.
Viewers can change the layout and nothing else - vncgrid never sends input to the servers it watches.

```sh
vncgrid --source game1=game1:5900 --source game2=game2:5900 --pin status=scoreboard:5900,right,400
```

Then open <http://localhost:6080/> (noVNC) or point a VNC viewer at port 5900.

## How it works

```
VNC server 1 ─┐                            ┌─ VNC viewer
VNC server 2 ─┼─ RFB clients → compositor ─┼─ noVNC (WebSocket)
VNC server N ─┘   (watch-only)   (layout)  └─ ...
```

- **Sources.** One RFB client per server. It can send exactly three messages: SetPixelFormat, SetEncodings and
  FramebufferUpdateRequest. There is no code that could send KeyEvent, PointerEvent or ClientCutText, and the tests
  hold the client to that. Security type None only; encodings Raw and CopyRect.
- **Sources that draw to fit.** A source given as `HOST:PORT,fit` is a server that draws a picture of its own
  rather than showing a screen (a scoreboard, a status panel). vncgrid asks it for a picture of exactly its tile's
  size, again whenever the layout changes it, with the protocol's own request for a size (SetDesktopSize of the
  ExtendedDesktopSize extension), and only once the server has said it takes such requests; the picture is then
  drawn as it comes, not scaled. A size the server refuses, or a server that does not know the extension, is
  scaled as any other. A source without `,fit` is never asked for a size.
- **On demand.** The sources are connected only while at least one viewer is (and `-linger` after the last one
  leaves), so an unwatched vncgrid costs the servers nothing.
- **Compositor.** Draws each source into its rectangle, scaled to fit with its shape kept (averaging when it
  shrinks, so text stays legible), at most `-fps` times per second and only what changed.
- **Viewers.** An RFB server (Raw encoding, security type None) that sends each viewer the blocks that changed.
  A viewer's keys and clicks go to the layout, never further.

## Layout

| Mode | |
|---|---|
| `grid` | every tile the same size; the number of columns is the one that gives the pictures the most room |
| `focus` | one tile takes `-focus-ratio` of the canvas; the others share the rest (on `-side`) in a grid of their own |

*Pins* (`-pin`) are sources shown along an edge at their own size, outside the tiles: a status panel, a clock.

| Viewer input | Effect |
|---|---|
| click a tile, or press `1`-`9` | focus that tile; the focused tile again: back to the grid |
| `Tab` | switch between grid and focus |
| `0`, `Escape` | grid |
| `+`, `-` | change the focused tile's share by 0.05 (0.2-0.9); the value is logged |

Each tile shows its number in its top-left corner (`-numbers=false` hides it). The layout is shared: all viewers see
the same picture, and any of them can change it.

## Flags

| Flag | Default | |
|---|---|---|
| `-source [NAME=]HOST:PORT[,fit]` | | a tile; repeat, the order gives the numbers; `,fit`: asked to draw at its tile's size |
| `-pin [NAME=]HOST:PORT,EDGE,SIZE` | | a pinned source: EDGE left/right/top/bottom, SIZE the strip's width or height |
| `-listen` | `:5900` | VNC viewers |
| `-http` | `:6080` | noVNC: WebSocket at `/websockify`, the files in `-web`, `/` redirects to the viewer; empty: off |
| `-web` | `/web` | noVNC's files (the image has them) |
| `-any-origin` | false | accept WebSocket connections from pages served elsewhere (by default only the page vncgrid serves itself may connect, so other web sites open in the same browser cannot) |
| `-size` | `1920x1080` | the canvas |
| `-aspect` | `4:3` | the sources' shape, used to choose the grid |
| `-layout` | `grid` | at start: `grid` or `focus` |
| `-focus` | 1 | the focused tile at start |
| `-focus-ratio` | 0.5 | the focused tile's share of the canvas |
| `-side` | `right` | where the other tiles go in focus mode |
| `-gap` | 4 | pixels between tiles |
| `-fps` | 5 | frames per second, at most, asked of each source and drawn |
| `-linger` | `10s` | how long the sources stay connected after the last viewer left |
| `-numbers` | true | show the tiles' numbers |
| `-name` | `vncgrid` | the desktop name viewers show |

## Security

Neither side has authentication: bind vncgrid to a trusted network and publish its ports on localhost only. The
image is `FROM scratch` (the binary, noVNC's files, nothing else) and runs as uid 65534; it needs no capabilities
and no writable filesystem.

## Building and testing

```sh
go test ./...                 # a fake RFB server and viewer in the process; no network, no X
docker build -t vncgrid .     # the image; tests run in the build
```

Go standard library only. noVNC (MPL-2.0) is copied unmodified from Debian's `novnc` package; its licence is at
`/licenses/novnc` in the image.
