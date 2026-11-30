package builder

import (
	"net/url"
	"strings"
	"testing"

	"easy_proxies/internal/config"

	C "github.com/sagernet/sing-box/constant"
	"github.com/sagernet/sing-box/option"
)

const (
	fixturePrivate = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
	fixturePublic  = "AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA="
	fixturePSK     = "AgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICE="
)

func TestBuildWireGuardNodeOutbound(t *testing.T) {
	rawURI := "wireguard://" + url.User(fixturePrivate).String() + "@198.51.100.10:51820?address=10.66.0.2%2F32%2Cfd00%3A%3A2%2F128&mtu=1420&presharedkey=" + url.QueryEscape(fixturePSK) + "&publickey=" + url.QueryEscape(fixturePublic) + "&reserved=12%2C34%2C56#WG-US-1"
	outbound, err := buildNodeOutbound("ur-wg-1", rawURI, false)
	if err != nil {
		t.Fatalf("buildNodeOutbound failed: %v", err)
	}
	if outbound.Type != C.TypeWireGuard {
		t.Fatalf("expected outbound type %q, got %q", C.TypeWireGuard, outbound.Type)
	}
	wgOpts, ok := outbound.Options.(*option.LegacyWireGuardOutboundOptions)
	if !ok {
		t.Fatalf("unexpected options type %T", outbound.Options)
	}
	if wgOpts.Server != "198.51.100.10" || wgOpts.ServerPort != 51820 {
		t.Fatalf("unexpected endpoint %s:%d", wgOpts.Server, wgOpts.ServerPort)
	}
	if wgOpts.PrivateKey != fixturePrivate {
		t.Fatal("incorrect private key")
	}
	if wgOpts.PeerPublicKey != fixturePublic {
		t.Fatal("incorrect peer public key")
	}
	if wgOpts.PreSharedKey != fixturePSK {
		t.Fatal("incorrect preshared key")
	}
	if wgOpts.MTU != 1420 {
		t.Fatalf("unexpected mtu %d", wgOpts.MTU)
	}
	if len(wgOpts.LocalAddress) != 2 || wgOpts.LocalAddress[0].String() != "10.66.0.2/32" || wgOpts.LocalAddress[1].String() != "fd00::2/128" {
		t.Fatalf("unexpected local addresses %+v", wgOpts.LocalAddress)
	}
	if len(wgOpts.Reserved) != 3 || wgOpts.Reserved[0] != 12 || wgOpts.Reserved[1] != 34 || wgOpts.Reserved[2] != 56 {
		t.Fatalf("unexpected reserved %+v", wgOpts.Reserved)
	}

	traits := describeNodeRoutingTraits(rawURI)
	if traits.ProtocolFamily != "wireguard" || traits.NodeMode != "wireguard/udp" {
		t.Fatalf("unexpected wireguard routing traits %+v", traits)
	}

	if err := setOutboundDetour(&outbound, "proxy-bootstrap"); err != nil {
		t.Fatalf("setOutboundDetour failed for wireguard: %v", err)
	}
	if wgOpts.Detour != "proxy-bootstrap" {
		t.Fatalf("expected detour to be set, got %q", wgOpts.Detour)
	}
}

func TestBuildWireGuardValidationRejectsMissingKeys(t *testing.T) {
	cases := []string{
		"wireguard://198.51.100.10:51820?publickey=pub",
		"wireguard://priv@198.51.100.10:51820",
		"wireguard://" + fixturePrivate + "@198.51.100.10:51820?publickey=" + fixturePublic + "&mtu=100",
		"wireguard://c2hvcnQ=@198.51.100.10:51820?publickey=" + fixturePublic,
		"wireguard://" + fixturePrivate + "@198.51.100.10:51820?publickey=c2hvcnQ=",
		"wireguard://" + fixturePrivate + "@198.51.100.10:51820?publickey=" + fixturePublic + "&presharedkey=c2hvcnQ=",
		"wireguard://" + fixturePrivate + "@198.51.100.10:51820?publickey=" + fixturePublic + "&network=bogus",
		"wg://" + fixturePrivate + "@%zz:51820",
	}
	for _, uri := range cases {
		if _, err := buildNodeOutbound("bad-wg", uri, false); err == nil {
			t.Fatal("expected error for invalid wireguard URI")
		} else if strings.Contains(err.Error(), "c2hvcnQ") || strings.Contains(err.Error(), fixturePrivate) {
			t.Fatal("invalid node error disclosed key material")
		}
	}
}

func TestWireGuardSubscriptionParsingAndClashRoundTrip(t *testing.T) {
	uri := "wireguard://privKeyBase64%2B%2F%3D@203.0.113.5:51820?address=172.16.0.2%2F32&mtu=1400&publickey=pubKeyBase64%2B%2F%3D#UR-WG-JP-1"
	if !config.IsProxyURI(uri) {
		t.Fatalf("expected IsProxyURI to accept %q", uri)
	}
	nodes, err := config.ParseSubscriptionContent(uri + "\nhttp://tok@proxy.example.com:443?security=tls&sni=proxy.example.com#UR-STD-US-1\n")
	if err != nil {
		t.Fatalf("ParseSubscriptionContent failed: %v", err)
	}
	if len(nodes) != 2 {
		t.Fatalf("expected 2 parsed nodes, got %d", len(nodes))
	}

	clashYAML := `proxies:
  - name: WG-Clash
    type: wireguard
    server: 203.0.113.9
    port: 51820
    ip: 172.16.0.2/32
    private-key: ` + fixturePrivate + `
    public-key: ` + fixturePublic + `
    mtu: 1408
    reserved: DCI4
`
	clashNodes, err := config.ParseSubscriptionContent(clashYAML)
	if err != nil || len(clashNodes) != 1 {
		t.Fatalf("expected 1 clash wireguard node, got %d, err=%v", len(clashNodes), err)
	}
	if _, err := buildNodeOutbound("wg-clash", clashNodes[0].URI, false); err != nil {
		t.Fatalf("expected converted clash wireguard URI %q to build cleanly: %v", clashNodes[0].URI, err)
	}
	if !strings.Contains(clashNodes[0].URI, "reserved=DCI4") {
		t.Fatal("lost scalar reserved bytes during conversion")
	}
	mixed := strings.ReplaceAll(clashYAML, "reserved: DCI4", "allowed-ips: [192.0.2.0/24]") +
		"  - {name: keep, type: http, server: 127.0.0.1, port: 8080}\n"
	nodes, err = config.ParseSubscriptionContent(mixed)
	if err != nil || len(nodes) != 1 || nodes[0].Name != "keep" {
		t.Fatal("restricted peer was broadened or an unrelated node was lost")
	}
}
