package builder

import (
	"encoding/base64"
	"errors"
	"strings"
	"testing"

	"easy_proxies/internal/config"
	poolout "easy_proxies/internal/outbound/pool"
	"github.com/sagernet/sing-box/option"
)

func TestUTLSFingerprintIsolatesInvalidClashNode(t *testing.T) {
	nodes, err := config.ParseSubscriptionContent(`proxies:
  - {name: bad, type: vless, server: bad.example, port: 443, uuid: 11111111-1111-4111-8111-111111111111, tls: true, client-fingerprint: unsafe}
  - {name: good, type: vless, server: good.example, port: 443, uuid: 22222222-2222-4222-8222-222222222222, tls: true, client-fingerprint: firefox}
`)
	if err != nil || len(nodes) != 2 {
		t.Fatalf("parse subscription: count=%d err=%v", len(nodes), err)
	}
	cfg := multiPortBuildConfig(false)
	cfg.Mode = "hybrid"
	nodes[0].Port, nodes[1].Port = 34000, 34001
	cfg.Nodes = nodes
	opts, err := Build(cfg)
	if err != nil {
		t.Fatal(err)
	}
	if len(opts.Outbounds) != 3 || opts.Outbounds[0].Tag != "good" || opts.Outbounds[1].Tag != poolout.Tag ||
		opts.Outbounds[2].Tag != poolout.Tag+"-good" {
		t.Fatalf("expected only the valid member and its pools, got %d outbounds", len(opts.Outbounds))
	}
	pool := opts.Outbounds[1].Options.(*poolout.Options)
	if len(pool.Members) != 1 || pool.Members[0] != "good" || len(pool.Metadata) != 1 || pool.Metadata["good"].Port != 34001 {
		t.Fatal("invalid member leaked into the pool or changed the valid port")
	}
	cfg.Nodes = nodes[:1]
	if HasValidNode(cfg) {
		t.Fatal("invalid fingerprint passed reload preflight")
	}
	if _, err := Build(cfg); !errors.Is(err, ErrNoValidNodes) {
		t.Fatalf("all-invalid subscription returned %v", err)
	}
}

func TestUTLSFingerprintRejectsUnknownWithoutEchoingInput(t *testing.T) {
	vmess := base64.StdEncoding.EncodeToString([]byte(`{"add":"host.example","id":"user","port":"443","tls":"tls","fp":"private-marker"}`))
	for _, uri := range []string{
		"http://host.example:443?security=tls&fp=private-marker",
		"vless://user@host.example?security=reality&pbk=test&fp=private-marker",
		"trojan://user@host.example?fp=private-marker",
		"anytls://user@host.example?fp=private-marker",
		"vmess://" + vmess,
	} {
		if _, err := buildNodeOutbound("test", uri, false); err == nil || !strings.Contains(err.Error(), "uTLS fingerprint") ||
			strings.Contains(err.Error(), "private-marker") {
			t.Errorf("%s: expected a redacted fingerprint error, got %v", strings.SplitN(uri, ":", 2)[0], err)
		}
	}
}

func TestUTLSFingerprintPreservesSupportedNamesAndDefaults(t *testing.T) {
	for _, fp := range []string{"", "chrome", "chrome_psk", "chrome_psk_shuffle", "chrome_padding_psk_shuffle",
		"chrome_pq", "chrome_pq_psk", "firefox", "edge", "safari", "360", "qq", "ios", "android", "random", "randomized"} {
		out, err := buildNodeOutbound("test", "vless://user@host.example?security=tls&fp="+fp, false)
		if err != nil {
			t.Fatalf("%q: %v", fp, err)
		}
		tls := out.Options.(*option.VLESSOutboundOptions).TLS
		if tls == nil || !tls.Enabled || tls.Insecure || (fp == "" && tls.UTLS != nil) ||
			(fp != "" && (tls.UTLS == nil || !tls.UTLS.Enabled || tls.UTLS.Fingerprint != fp)) {
			t.Fatalf("changed TLS options for %q", fp)
		}
	}
	out, err := buildNodeOutbound("test", "vless://user@host.example?security=reality&pbk=test", false)
	if err != nil {
		t.Fatal(err)
	}
	if fp := out.Options.(*option.VLESSOutboundOptions).TLS.UTLS; fp == nil || fp.Fingerprint != "chrome" {
		t.Fatalf("lost Reality default: %v", fp)
	}
}
