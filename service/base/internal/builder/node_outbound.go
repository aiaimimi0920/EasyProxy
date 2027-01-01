package builder

import (
	"fmt"
	"net"
	"net/netip"
	"net/url"
	"strings"

	"easy_proxies/internal/config"

	C "github.com/sagernet/sing-box/constant"
	"github.com/sagernet/sing-box/option"
)

// BuildNodeOutbound constructs a standalone sing-box outbound option for one node URI.
func BuildNodeOutbound(tag, rawURI string, skipCertVerify bool) (option.Outbound, error) {
	return buildNodeOutbound(tag, rawURI, skipCertVerify)
}

func buildNodeOutbound(tag, rawURI string, skipCertVerify bool) (option.Outbound, error) {
	parsed, err := url.Parse(rawURI)
	if err != nil {
		if scheme, _, ok := strings.Cut(rawURI, ":"); ok && (strings.EqualFold(scheme, "wireguard") || strings.EqualFold(scheme, "wg")) {
			return option.Outbound{}, fmt.Errorf("malformed wireguard URI")
		}
		return option.Outbound{}, fmt.Errorf("parse uri: %w", err)
	}
	switch strings.ToLower(parsed.Scheme) {
	case "http":
		opts, err := buildHTTPOptions(parsed, skipCertVerify)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeHTTP, Tag: tag, Options: &opts}, nil
	case "socks5":
		opts, err := buildSOCKSOptions(parsed)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeSOCKS, Tag: tag, Options: &opts}, nil
	case "vless":
		opts, err := buildVLESSOptions(parsed, skipCertVerify)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeVLESS, Tag: tag, Options: &opts}, nil
	case "hysteria2", "hy2":
		opts, err := buildHysteria2Options(parsed, skipCertVerify)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeHysteria2, Tag: tag, Options: &opts}, nil
	case "ss", "shadowsocks":
		opts, err := buildShadowsocksOptions(parsed)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeShadowsocks, Tag: tag, Options: &opts}, nil
	case "trojan":
		opts, err := buildTrojanOptions(parsed, skipCertVerify)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeTrojan, Tag: tag, Options: &opts}, nil
	case "vmess":
		opts, err := buildVMessOptions(rawURI, skipCertVerify)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeVMess, Tag: tag, Options: &opts}, nil
	case "anytls":
		opts, err := buildAnyTLSOptions(parsed, skipCertVerify)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeAnyTLS, Tag: tag, Options: &opts}, nil
	case "wireguard", "wg":
		opts, err := buildWireGuardOptions(parsed)
		if err != nil {
			return option.Outbound{}, err
		}
		return option.Outbound{Type: C.TypeWireGuard, Tag: tag, Options: &opts}, nil
	default:
		return option.Outbound{}, fmt.Errorf("unsupported scheme %q", parsed.Scheme)
	}
}

// Only a fixed, direct TCP upstream can prove that switching the probe
// destination would redial the same socket. Use the parsed outbound, not the URI.
func fixedProbeEndpoint(node config.NodeConfig, outbound option.Outbound) netip.AddrPort {
	id, managed := strings.CutPrefix(node.SourceRef, "manifest:proxy_runtime_node_")
	if node.SourceKind != "proxy_uri" || !managed || id == "" || strings.Trim(id, "0123456789") != "" {
		return netip.AddrPort{}
	}
	switch outbound.Type {
	case C.TypeVMess, C.TypeVLESS, C.TypeShadowsocks:
	default:
		return netip.AddrPort{}
	}
	dialer, ok := outbound.Options.(option.DialerOptionsWrapper)
	if !ok || dialer.TakeDialerOptions().Detour != "" {
		return netip.AddrPort{}
	}
	server, ok := outbound.Options.(option.ServerOptionsWrapper)
	if !ok {
		return netip.AddrPort{}
	}
	opts := server.TakeServerOptions()
	ip, err := netip.ParseAddr(opts.Server)
	if err != nil || !ip.Is4() || opts.ServerPort == 0 {
		return netip.AddrPort{}
	}
	return netip.AddrPortFrom(ip, opts.ServerPort)
}

func nodeEndpointDomain(rawURI string) string {
	u, err := url.Parse(strings.TrimSpace(rawURI))
	if err != nil {
		return ""
	}
	host := strings.ToLower(strings.TrimSuffix(strings.TrimSpace(u.Hostname()), "."))
	if host == "" || net.ParseIP(host) != nil {
		return ""
	}
	return host
}

// HasValidNode reports whether at least one configured node can be materialized
// into a sing-box outbound. It is intentionally a short-circuiting preflight
// used by the box manager before a reload can tear down a working instance.
func HasValidNode(cfg *config.Config) bool {
	if cfg == nil {
		return false
	}
	for _, node := range cfg.Nodes {
		if _, err := buildNodeOutbound("validation", node.URI, cfg.SkipCertVerify); err == nil {
			return true
		}
	}
	return false
}
