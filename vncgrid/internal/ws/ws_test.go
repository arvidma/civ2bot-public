package ws

import (
	"bufio"
	"crypto/rand"
	"encoding/binary"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// clientFrame builds a masked frame as a browser sends it.
func clientFrame(op byte, payload []byte) []byte {
	b := []byte{0x80 | op}
	switch n := len(payload); {
	case n < 126:
		b = append(b, 0x80|byte(n))
	default:
		b = append(b, 0x80|126)
		b = binary.BigEndian.AppendUint16(b, uint16(n))
	}
	mask := make([]byte, 4)
	rand.Read(mask)
	b = append(b, mask...)
	for i, c := range payload {
		b = append(b, c^mask[i&3])
	}
	return b
}

func readServerFrame(t *testing.T, r *bufio.Reader) (byte, []byte) {
	t.Helper()
	head := make([]byte, 2)
	if _, err := io.ReadFull(r, head); err != nil {
		t.Fatal(err)
	}
	if head[1]&0x80 != 0 {
		t.Fatal("server frames must not be masked")
	}
	n := int(head[1] & 0x7f)
	if n == 126 {
		b := make([]byte, 2)
		io.ReadFull(r, b)
		n = int(binary.BigEndian.Uint16(b))
	}
	p := make([]byte, n)
	io.ReadFull(r, p)
	return head[0] & 0x0f, p
}

func TestEchoPingAndClose(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := Upgrade(w, r)
		if err != nil {
			return
		}
		defer c.Close()
		buf := make([]byte, 1000)
		for {
			n, err := c.Read(buf)
			if err != nil {
				return
			}
			c.Write(buf[:n])
		}
	}))
	defer srv.Close()
	conn, err := net.Dial("tcp", strings.TrimPrefix(srv.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	conn.Write([]byte("GET /websockify HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
		"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\n\r\n"))
	r := bufio.NewReader(conn)
	resp, err := http.ReadResponse(r, nil)
	if err != nil {
		t.Fatal(err)
	}
	// The accept value for this key is given in RFC 6455 §1.3.
	if resp.StatusCode != 101 || resp.Header.Get("Sec-WebSocket-Accept") != "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" ||
		resp.Header.Get("Sec-WebSocket-Protocol") != "binary" {
		t.Fatalf("handshake: %v %v", resp.Status, resp.Header)
	}
	long := []byte(strings.Repeat("x", 300))
	conn.Write(clientFrame(opBinary, []byte("hello")))
	if op, p := readServerFrame(t, r); op != opBinary || string(p) != "hello" {
		t.Errorf("echo %d %q", op, p)
	}
	conn.Write(clientFrame(opPing, []byte("p")))
	if op, p := readServerFrame(t, r); op != opPong || string(p) != "p" {
		t.Errorf("pong %d %q", op, p)
	}
	conn.Write(clientFrame(opBinary, long))
	var got []byte
	for len(got) < len(long) {
		_, p := readServerFrame(t, r)
		got = append(got, p...)
	}
	if string(got) != string(long) {
		t.Errorf("long message came back as %d bytes", len(got))
	}
	conn.Write(clientFrame(opClose, []byte{0x03, 0xe8}))
	if op, _ := readServerFrame(t, r); op != opClose {
		t.Errorf("want a close frame, got %d", op)
	}
}

func TestSameOrigin(t *testing.T) {
	for _, c := range []struct {
		origin, host string
		ok           bool
	}{
		{"", "localhost:6100", true},
		{"http://localhost:6100", "localhost:6100", true},
		{"http://evil.example", "localhost:6100", false},
		{"http://localhost:6101", "localhost:6100", false},
	} {
		r := httptest.NewRequest("GET", "/websockify", nil)
		r.Host = c.host
		if c.origin != "" {
			r.Header.Set("Origin", c.origin)
		}
		if SameOrigin(r) != c.ok {
			t.Errorf("origin %q host %q: want %v", c.origin, c.host, c.ok)
		}
	}
}
