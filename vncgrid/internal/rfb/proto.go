// Package rfb implements the two halves of the RFB (VNC) protocol that vncgrid needs: a watch-only client that
// receives a server's framebuffer (source.go) and a server that hands a composed picture to viewers (server.go).
//
// Reference: RFC 6143, "The Remote Framebuffer Protocol".
package rfb

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
)

// Message types, client to server (RFC 6143 §7.5).
const (
	msgSetPixelFormat           = 0
	msgSetEncodings             = 2
	msgFramebufferUpdateRequest = 3
	msgKeyEvent                 = 4
	msgPointerEvent             = 5
	msgClientCutText            = 6
	msgSetDesktopSize           = 251 // the ExtendedDesktopSize extension: a size asked of the server
)

// Message types, server to client (RFC 6143 §7.6).
const (
	msgFramebufferUpdate   = 0
	msgSetColourMapEntries = 1
	msgBell                = 2
	msgServerCutText       = 3
)

// Encodings (RFC 6143 §7.7).
const (
	encRaw         int32 = 0
	encCopyRect    int32 = 1
	encDesktopSize int32 = -223
	// encExtendedDesktopSize: the framebuffer has a new size, and the server takes requests for one.
	encExtendedDesktopSize int32 = -308
)

const (
	secInvalid = 0
	secNone    = 1

	// MaxDimension bounds the width and height accepted from a peer, so a broken or hostile peer cannot make
	// either side allocate an absurd framebuffer.
	MaxDimension = 8192

	// maxCutText bounds how much clipboard text is skipped before the peer is considered broken.
	maxCutText = 1 << 20
)

// PixelFormat is the wire description of a pixel (RFC 6143 §7.4).
type PixelFormat struct {
	BitsPerPixel, Depth             uint8
	BigEndian, TrueColour           bool
	RedMax, GreenMax, BlueMax       uint16
	RedShift, GreenShift, BlueShift uint8
}

// RGBX is the format vncgrid uses internally and asks every source for: 32 bits per pixel, little-endian, so the
// bytes in memory are R, G, B and one unused byte.
var RGBX = PixelFormat{BitsPerPixel: 32, Depth: 24, TrueColour: true, RedMax: 255, GreenMax: 255, BlueMax: 255,
	RedShift: 0, GreenShift: 8, BlueShift: 16}

func (pf PixelFormat) marshal() []byte {
	b := make([]byte, 16)
	b[0], b[1] = pf.BitsPerPixel, pf.Depth
	b[2], b[3] = boolByte(pf.BigEndian), boolByte(pf.TrueColour)
	binary.BigEndian.PutUint16(b[4:], pf.RedMax)
	binary.BigEndian.PutUint16(b[6:], pf.GreenMax)
	binary.BigEndian.PutUint16(b[8:], pf.BlueMax)
	b[10], b[11], b[12] = pf.RedShift, pf.GreenShift, pf.BlueShift
	return b
}

func unmarshalPixelFormat(b []byte) PixelFormat {
	return PixelFormat{BitsPerPixel: b[0], Depth: b[1], BigEndian: b[2] != 0, TrueColour: b[3] != 0,
		RedMax: binary.BigEndian.Uint16(b[4:]), GreenMax: binary.BigEndian.Uint16(b[6:]),
		BlueMax: binary.BigEndian.Uint16(b[8:]), RedShift: b[10], GreenShift: b[11], BlueShift: b[12]}
}

// validForServer reports whether the server side can produce pixels in this format.
func (pf PixelFormat) validForServer() error {
	switch pf.BitsPerPixel {
	case 8, 16, 32:
	default:
		return fmt.Errorf("unsupported bits per pixel %d", pf.BitsPerPixel)
	}
	if !pf.TrueColour {
		return errors.New("colour-map pixel formats are not supported")
	}
	if pf.RedMax == 0 || pf.GreenMax == 0 || pf.BlueMax == 0 {
		return errors.New("a colour channel has max 0")
	}
	return nil
}

func boolByte(v bool) byte {
	if v {
		return 1
	}
	return 0
}

// protocolVersion parses "RFB xxx.yyy\n" and returns the version both sides will speak: 3.3, 3.7 or 3.8.
func protocolVersion(b []byte) (int, error) {
	var major, minor int
	if _, err := fmt.Sscanf(string(b), "RFB %03d.%03d\n", &major, &minor); err != nil || len(b) != 12 {
		return 0, fmt.Errorf("not an RFB peer: %q", b)
	}
	switch {
	case major != 3 || minor < 3:
		return 0, fmt.Errorf("unsupported RFB version %d.%d", major, minor)
	case minor >= 8: // including 3.889 (Apple)
		return 8, nil
	case minor == 7:
		return 7, nil
	default:
		return 3, nil
	}
}

func versionString(minor int) []byte { return []byte(fmt.Sprintf("RFB 003.%03d\n", minor)) }

// readReason reads the u32-length-prefixed reason string that follows a failure.
func readReason(r io.Reader) string {
	var n uint32
	if binary.Read(r, binary.BigEndian, &n) != nil || n > 4096 {
		return "(no reason given)"
	}
	b := make([]byte, n)
	if _, err := io.ReadFull(r, b); err != nil {
		return "(no reason given)"
	}
	return string(b)
}

func writeReason(w io.Writer, reason string) {
	b := make([]byte, 4+len(reason))
	binary.BigEndian.PutUint32(b, uint32(len(reason)))
	copy(b[4:], reason)
	_, _ = w.Write(b)
}
