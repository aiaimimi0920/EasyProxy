package pool

import (
	"net/netip"
	"strings"

	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

// Official Cloudflare edge IPv4/IPv6 CIDR blocks where Cloudflare Workers
// TCP connect() rejects outbound connections unless a custom proxy_ip is configured.
var cloudflareRestrictedPrefixes = mustParsePrefixes([]string{
	"173.245.48.0/20",
	"103.21.244.0/22",
	"103.22.200.0/22",
	"103.31.4.0/22",
	"141.101.64.0/18",
	"108.162.192.0/18",
	"190.93.240.0/20",
	"188.114.96.0/20",
	"197.234.240.0/22",
	"198.41.128.0/17",
	"162.158.0.0/15",
	"104.16.0.0/13",
	"104.24.0.0/14",
	"172.64.0.0/13",
	"131.0.72.0/22",
	"2400:cb00::/32",
	"2606:4700::/32",
	"2803:f800::/32",
	"2405:b500::/32",
	"2405:8100::/32",
	"2a06:98c0::/29",
	"2c0f:f248::/32",
})

var cloudflareRestrictedDomainSuffixes = []string{
	"cloudflare.com",
	"cloudflare-dns.com",
	"cloudflareclient.com",
	"cloudflareinsights.com",
	"workers.dev",
	"pages.dev",
	"openai.com",
	"chatgpt.com",
	"oaistatic.com",
	"oaiusercontent.com",
	"claude.ai",
	"anthropic.com",
}

func mustParsePrefixes(raw []string) []netip.Prefix {
	out := make([]netip.Prefix, 0, len(raw))
	for _, item := range raw {
		out = append(out, netip.MustParsePrefix(item))
	}
	return out
}

func isCloudflareRestrictedDestination(dst M.Socksaddr) bool {
	if dst.IsIP() {
		addr := dst.Addr.Unmap()
		for _, prefix := range cloudflareRestrictedPrefixes {
			if prefix.Contains(addr) {
				return true
			}
		}
		return false
	}
	return isCloudflareRestrictedHost(dst.Fqdn)
}

func isCloudflareRestrictedHost(host string) bool {
	clean := strings.ToLower(strings.TrimSuffix(strings.TrimSpace(host), "."))
	if clean == "" {
		return false
	}
	if addr, err := netip.ParseAddr(clean); err == nil {
		addr = addr.Unmap()
		for _, prefix := range cloudflareRestrictedPrefixes {
			if prefix.Contains(addr) {
				return true
			}
		}
		return false
	}
	for _, suffix := range cloudflareRestrictedDomainSuffixes {
		if clean == suffix || strings.HasSuffix(clean, "."+suffix) {
			return true
		}
	}
	return false
}

func filterProbeTargetsForMember(meta MemberMeta, targets []monitor.ProbeTargetSpec) []monitor.ProbeTargetSpec {
	if !meta.CloudflareRestricted || len(targets) <= 1 {
		return targets
	}
	filtered := make([]monitor.ProbeTargetSpec, 0, len(targets))
	for _, target := range targets {
		if isCloudflareRestrictedDestination(target.Dst) || isCloudflareRestrictedHost(target.Host) {
			continue
		}
		filtered = append(filtered, target)
	}
	if len(filtered) == 0 {
		return targets
	}
	return filtered
}
