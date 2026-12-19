package geoip

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestExtractHostFromURISupportsHTTPAndSOCKS5(t *testing.T) {
	tests := []struct {
		name string
		uri  string
		want string
	}{
		{name: "http", uri: "http://alice:secret@example.com:8080", want: "example.com"},
		{name: "https", uri: "https://alice:secret@connect.bringyour.com:443#UR-STD-FR-1", want: "connect.bringyour.com"},
		{name: "socks5", uri: "socks5://alice:secret@99.144.123.135:30350", want: "99.144.123.135"},
		{name: "wireguard", uri: "wireguard://privkey@198.51.100.42:51820?publickey=pub#UR-WG-DE-2", want: "198.51.100.42"},
		{name: "wg", uri: "wg://privkey@wg.example.net:51820#WG-US", want: "wg.example.net"},
		{name: "vmess-b64", uri: "vmess://eyJhZGQiOiIyMDMuMC4xMTMuNzciLCJwb3J0IjoiNDQzIiwiaWQiOiJ1dWlkIn0=", want: "203.0.113.77"},
	}

	for _, tt := range tests {
		if got := extractHostFromURI(tt.uri); got != tt.want {
			t.Fatalf("%s: extractHostFromURI(%q) = %q, want %q", tt.name, tt.uri, got, tt.want)
		}
	}
}

func TestRegionFromURNetworkHintOverridesSharedIngressCountry(t *testing.T) {
	fr, ok := RegionFromURNetworkHint("UR-STD-FR-1", "https://token@connect.bringyour.com:443#UR-STD-FR-1")
	if !ok || fr.ISOCode != "FR" || fr.Code != RegionOther || fr.Country != "France" {
		t.Fatalf("UR-STD-FR-1 hint = %+v, ok=%v; want FR/other/France", fr, ok)
	}

	hu, ok := RegionFromURNetworkHint("", "https://token@connect.bringyour.com:443#UR-STD-HU-13")
	if !ok || hu.ISOCode != "HU" || hu.Code != RegionOther || hu.Country != "Hungary" {
		t.Fatalf("UR-STD-HU-13 fragment hint = %+v, ok=%v; want HU/other/Hungary", hu, ok)
	}

	us, ok := RegionFromURNetworkHint("UR-WG-US-6", "")
	if !ok || us.ISOCode != "US" || us.Code != RegionUS || us.Country != "United States" {
		t.Fatalf("UR-WG-US-6 hint = %+v, ok=%v; want US/us/United States", us, ok)
	}

	hk, ok := RegionFromURNetworkHint("UR-STD-HK-2", "")
	if !ok || hk.ISOCode != "HK" || hk.Code != RegionHK || hk.Country != "Hong Kong" {
		t.Fatalf("UR-STD-HK-2 hint = %+v, ok=%v; want HK/hk/Hong Kong", hk, ok)
	}

	if _, ok := RegionFromURNetworkHint("UR-STD-XX-1", "https://token@connect.bringyour.com:443#UR-STD-XX-1"); ok {
		t.Fatal("unknown XX hint should fall back to IP lookup")
	}
}

func TestEnsureDatabaseRejectsCorruptExistingMMDB(t *testing.T) {
	path := filepath.Join(t.TempDir(), "corrupt.mmdb")
	data := make([]byte, 2048)
	copy(data[len(data)-len("MaxMind.com"):], "MaxMind.com")
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}

	err := EnsureDatabase(path)
	if err == nil {
		t.Fatal("EnsureDatabase() accepted a corrupt existing MMDB")
	}
	if !strings.Contains(err.Error(), "validate existing geoip database") {
		t.Fatalf("EnsureDatabase() error = %v, want existing database validation error", err)
	}
}
