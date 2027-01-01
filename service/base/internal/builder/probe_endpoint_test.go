package builder

import (
	"net/netip"
	"testing"

	"easy_proxies/internal/config"
	C "github.com/sagernet/sing-box/constant"
	"github.com/sagernet/sing-box/option"
)

func TestFixedProbeEndpointUsesParsedManagedDirectOutbound(t *testing.T) {
	node := config.NodeConfig{SourceKind: "proxy_uri", SourceRef: "manifest:proxy_runtime_node_12"}
	server := option.ServerOptions{Server: "192.0.2.7", ServerPort: 1234}
	for _, out := range []option.Outbound{
		{Type: C.TypeVMess, Options: &option.VMessOutboundOptions{ServerOptions: server}},
		{Type: C.TypeShadowsocks, Options: &option.ShadowsocksOutboundOptions{ServerOptions: server}},
		{Type: C.TypeVLESS, Options: &option.VLESSOutboundOptions{ServerOptions: server}},
	} {
		if got := fixedProbeEndpoint(node, out); got != netip.MustParseAddrPort("192.0.2.7:1234") {
			t.Fatalf("%s: got %v", out.Type, got)
		}
		if err := setOutboundDetour(&out, "bootstrap"); err != nil || fixedProbeEndpoint(node, out).IsValid() {
			t.Fatalf("%s: detour must not short circuit: %v", out.Type, err)
		}
	}
	for _, raw := range []string{"http://192.0.2.7:1234", "vless://fixture@proxy.invalid:1234", "vless://fixture@[2001:db8::1]:1234"} {
		out, err := buildNodeOutbound("test", raw, false)
		if err != nil || fixedProbeEndpoint(node, out).IsValid() {
			t.Fatalf("unexpected endpoint for %s: %v", raw, err)
		}
	}
	for _, ref := range []string{"", "manifest:proxy_guest_node_1", "manifest:proxy_runtime_node_external"} {
		node.SourceRef = ref
		out := option.Outbound{Type: C.TypeVMess, Options: &option.VMessOutboundOptions{ServerOptions: server}}
		if fixedProbeEndpoint(node, out).IsValid() {
			t.Fatalf("unexpected endpoint for %q", ref)
		}
	}
}
