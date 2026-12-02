// Package ws is the server side of WebSocket (RFC 6455), just enough to carry RFB to noVNC in a browser: binary
// messages both ways, ping/pong and close.
package ws

import (
	"bufio"
	"crypto/sha1"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

const (
	opContinuation = 0x0
	opText         = 0x1
	opBinary       = 0x2
	opClose        = 0x8
	opPing         = 0x9
	opPong         = 0xA
)

// SameOrigin reports whether a browser request comes from a page served by the same host. Requests without an
// Origin header (not from a browser page) pass. This keeps other web sites open in the viewer's browser from
// connecting to the stream.
func SameOrigin(r *http.Request) bool {
	origin := r.Header.Get("Origin")
	if origin == "" {
		return true
	}
	u, err := url.Parse(origin)
	return err == nil && strings.EqualFold(u.Host, r.Host)
}

// Conn is one WebSocket connection. Read returns the payload of binary (and text) messages as one byte stream;
// Write sends each call as one binary message.
type Conn struct {
	conn net.Conn
	r    *bufio.Reader

	rmu       sync.Mutex
	remaining uint64
	mask      [4]byte
	maskPos   int

	wmu    sync.Mutex
	closed bool
}

func headerHas(h http.Header, name, token string) bool {
	for _, v := range h.Values(name) {
		for _, part := range strings.Split(v, ",") {
			if strings.EqualFold(strings.TrimSpace(part), token) {
				return true
			}
		}
	}
	return false
}

// Upgrade answers a WebSocket handshake and takes over the connection. On failure it has answered with an HTTP error.
func Upgrade(w http.ResponseWriter, r *http.Request) (*Conn, error) {
	key := r.Header.Get("Sec-WebSocket-Key")
	if r.Method != http.MethodGet || !headerHas(r.Header, "Connection", "upgrade") ||
		!headerHas(r.Header, "Upgrade", "websocket") || key == "" {
		http.Error(w, "WebSocket only", http.StatusBadRequest)
		return nil, errors.New("not a WebSocket handshake")
	}
	if r.Header.Get("Sec-WebSocket-Version") != "13" {
		w.Header().Set("Sec-WebSocket-Version", "13")
		http.Error(w, "unsupported WebSocket version", http.StatusUpgradeRequired)
		return nil, errors.New("unsupported WebSocket version")
	}
	conn, rw, err := http.NewResponseController(w).Hijack()
	if err != nil {
		http.Error(w, "cannot upgrade", http.StatusInternalServerError)
		return nil, err
	}
	sum := sha1.Sum([]byte(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))
	resp := "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
		"Sec-WebSocket-Accept: " + base64.StdEncoding.EncodeToString(sum[:]) + "\r\n"
	if headerHas(r.Header, "Sec-WebSocket-Protocol", "binary") {
		resp += "Sec-WebSocket-Protocol: binary\r\n"
	}
	_ = conn.SetDeadline(time.Time{})
	if _, err := conn.Write([]byte(resp + "\r\n")); err != nil {
		conn.Close()
		return nil, err
	}
	return &Conn{conn: conn, r: rw.Reader}, nil
}

func (c *Conn) SetDeadline(t time.Time) error { return c.conn.SetDeadline(t) }

// Read reads message payload. Control frames are handled on the way: a ping is answered, a close ends the stream.
func (c *Conn) Read(p []byte) (int, error) {
	c.rmu.Lock()
	defer c.rmu.Unlock()
	for c.remaining == 0 {
		if err := c.nextFrame(); err != nil {
			return 0, err
		}
	}
	if uint64(len(p)) > c.remaining {
		p = p[:c.remaining]
	}
	n, err := c.r.Read(p)
	for i := range n {
		p[i] ^= c.mask[c.maskPos]
		c.maskPos = (c.maskPos + 1) & 3
	}
	c.remaining -= uint64(n)
	return n, err
}

// nextFrame reads frame headers until a data frame with a payload starts.
func (c *Conn) nextFrame() error {
	var head [2]byte
	if _, err := io.ReadFull(c.r, head[:]); err != nil {
		return err
	}
	op := head[0] & 0x0f
	if head[1]&0x80 == 0 {
		return errors.New("unmasked frame from the client")
	}
	size := uint64(head[1] & 0x7f)
	switch size {
	case 126:
		var b [2]byte
		if _, err := io.ReadFull(c.r, b[:]); err != nil {
			return err
		}
		size = uint64(binary.BigEndian.Uint16(b[:]))
	case 127:
		var b [8]byte
		if _, err := io.ReadFull(c.r, b[:]); err != nil {
			return err
		}
		size = binary.BigEndian.Uint64(b[:])
	}
	if _, err := io.ReadFull(c.r, c.mask[:]); err != nil {
		return err
	}
	c.maskPos = 0
	switch op {
	case opContinuation, opText, opBinary:
		c.remaining = size
		return nil
	case opPing, opPong, opClose:
		if size > 125 {
			return errors.New("oversized control frame")
		}
		payload := make([]byte, size)
		if _, err := io.ReadFull(c.r, payload); err != nil {
			return err
		}
		for i := range payload {
			payload[i] ^= c.mask[i&3]
		}
		switch op {
		case opPing:
			return c.writeFrame(opPong, payload)
		case opClose:
			_ = c.writeFrame(opClose, payload[:min(len(payload), 2)])
			return io.EOF
		}
		return nil
	default:
		return fmt.Errorf("unknown WebSocket opcode %d", op)
	}
}

func (c *Conn) Write(p []byte) (int, error) {
	if err := c.writeFrame(opBinary, p); err != nil {
		return 0, err
	}
	return len(p), nil
}

func (c *Conn) writeFrame(op byte, p []byte) error {
	c.wmu.Lock()
	defer c.wmu.Unlock()
	if c.closed {
		return net.ErrClosed
	}
	head := []byte{0x80 | op, 0}
	switch n := len(p); {
	case n < 126:
		head[1] = byte(n)
	case n <= 0xffff:
		head[1] = 126
		head = binary.BigEndian.AppendUint16(head, uint16(n))
	default:
		head[1] = 127
		head = binary.BigEndian.AppendUint64(head, uint64(n))
	}
	bufs := net.Buffers{head, p}
	_, err := bufs.WriteTo(c.conn)
	if op == opClose {
		c.closed = true
	}
	return err
}

// Close sends a close frame (best effort) and closes the connection.
func (c *Conn) Close() error {
	_ = c.writeFrame(opClose, []byte{0x03, 0xe8}) // 1000: normal closure
	return c.conn.Close()
}
