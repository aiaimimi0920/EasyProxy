package gatewayroute

import (
	"testing"

	"github.com/sagernet/sing-box/adapter"
)

func TestGatewayLeavesConnectionLifecycleToRouter(t *testing.T) {
	out := any((*routeOutbound)(nil))
	if _, ok := out.(adapter.ConnectionHandlerEx); ok {
		t.Fatal("gateway intercepted TCP lifecycle")
	}
	if _, ok := out.(adapter.PacketConnectionHandlerEx); ok {
		t.Fatal("gateway intercepted UDP lifecycle")
	}
}
