package main

import "testing"

func TestParseTile(t *testing.T) {
	cases := []struct {
		spec, name, addr string
		fit, ok          bool
	}{
		{"game1=game1:5900", "game1", "game1:5900", false, true},
		{"game1:5900", "game1", "game1:5900", false, true},
		{"scoreboard=scoreboard:5900,fit", "scoreboard", "scoreboard:5900", true, true},
		{"scoreboard:5900,fit", "scoreboard", "scoreboard:5900", true, true},
		{"scoreboard=scoreboard:5900,fill", "", "", false, false},
		{"nowhere", "", "", false, false},
	}
	for _, c := range cases {
		name, addr, fit, err := parseTile(c.spec)
		if (err == nil) != c.ok || c.ok && (name != c.name || addr != c.addr || fit != c.fit) {
			t.Errorf("%q: %q %q fit=%v err=%v", c.spec, name, addr, fit, err)
		}
	}
}
