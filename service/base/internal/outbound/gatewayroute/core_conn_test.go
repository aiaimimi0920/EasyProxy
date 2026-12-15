package gatewayroute

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"strings"
	"testing"

	"easy_proxies/internal/monitor"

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
	for _, tc := range []struct {
		policy, logPath, source string
	}{
		{"DIRECT", "gateway direct", "gateway_direct_dial"},
		{"PROXY", "gateway direct fallback", "gateway_direct_fallback_dial"},
	} {
		t.Run(tc.source, func(t *testing.T) {
			logger := &capturedConnectionLog{ContextLogger: log.NewNOPFactory().Logger()}
			manager := sbroute.NewConnectionManager(logger)
			defer manager.Close()
			mgr, err := monitor.NewManager(monitor.Config{})
			if err != nil {
				t.Fatal(err)
			}
			defer mgr.Stop()
			direct := &recordingOutbound{dialErr: &net.OpError{Op: "dial", Net: "tcp", Err: os.ErrDeadlineExceeded}}
			gateway := newTestRoute(nil, tc.policy, "DIRECT", direct, nil)
			gateway.monitor = mgr
			const target = "192.0.2.1:5244"
			dial := func(ctx context.Context) {
				in, client := net.Pipe()
				defer client.Close()
				defer in.Close()
				logsBefore := len(logger.lines)
				var handshakeErr error
				manager.NewConnection(ctx, gateway, in, adapter.InboundContext{
					Destination: M.ParseSocksaddr(target),
				}, func(err error) { handshakeErr = err })
				if !errors.Is(handshakeErr, direct.dialErr) || len(logger.lines) != logsBefore+1 ||
					!strings.Contains(logger.lines[len(logger.lines)-1], "using outbound/"+Type+"["+Tag+"]: "+tc.logPath+":") {
					t.Fatalf("handshakeErr=%v logs=%v", handshakeErr, logger.lines)
				}
			}
			dial(context.Background())
			dial(context.Background())
			ctx, cancel := context.WithCancel(context.Background())
			cancel()
			direct.dialErr = context.Canceled
			dial(ctx)
			diag := mgr.ConnectionDiagnostics()
			if len(logger.lines) != 3 || diag.TotalFailures != 2 || diag.BySource[tc.source] != 2 ||
				diag.ByCategory[monitor.ConnErrorIOTimeout] != 2 || diag.SuppressedLogs != 0 ||
				diag.CancelledBySource[tc.source] != 1 || len(diag.TopMembers) != 0 ||
				len(diag.TopTargets) != 1 || diag.TopTargets[0].Key != target || diag.TopTargets[0].Count != 2 {
				t.Fatalf("logs=%v diagnostics=%+v", logger.lines, diag)
			}
		})
	}
}
