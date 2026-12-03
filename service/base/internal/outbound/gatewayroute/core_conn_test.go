package gatewayroute

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"testing"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/log"
	sbroute "github.com/sagernet/sing-box/route"
	M "github.com/sagernet/sing/common/metadata"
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

type capturedConnectionLog struct {
	log.ContextLogger
	lines []string
}

func (l *capturedConnectionLog) ErrorContext(_ context.Context, args ...any) {
	l.lines = append(l.lines, fmt.Sprint(args...))
}

func TestRouterLogsFinalGatewayPathAndStillFailsTheHandshake(t *testing.T) {
	logger := &capturedConnectionLog{ContextLogger: log.NewNOPFactory().Logger()}
	manager := sbroute.NewConnectionManager(logger)
	defer manager.Close()
	direct := &recordingOutbound{dialErr: context.DeadlineExceeded}
	gateway := newTestRoute(nil, "PROXY", "DIRECT", direct, nil)
	in, client := net.Pipe()
	defer client.Close()
	defer in.Close()
	var handshakeErr error
	manager.NewConnection(context.Background(), gateway, in, adapter.InboundContext{
		Destination: M.ParseSocksaddr("192.0.2.1:1234"),
	}, func(err error) { handshakeErr = err })
	if !errors.Is(handshakeErr, context.DeadlineExceeded) || len(logger.lines) != 1 ||
		!strings.Contains(logger.lines[0], "using outbound/"+Type+"["+Tag+"]: gateway direct fallback:") {
		t.Fatalf("handshakeErr=%v logs=%v", handshakeErr, logger.lines)
	}
}
