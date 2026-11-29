package gatewayroute

import (
	"context"
	"errors"
	"fmt"
	"net"
	"sync"
	"testing"

	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/adapter"
	sboutbound "github.com/sagernet/sing-box/adapter/outbound"
	"github.com/sagernet/sing-box/log"
	M "github.com/sagernet/sing/common/metadata"
	"github.com/sagernet/sing/service"
)

type captureGatewayLogger struct {
	log.ContextLogger
	mu     sync.Mutex
	errors []string
}

func (l *captureGatewayLogger) ErrorContext(_ context.Context, args ...any) {
	l.mu.Lock()
	l.errors = append(l.errors, fmt.Sprint(args...))
	l.mu.Unlock()
}

type failingDirectOutbound struct {
	adapter.Outbound
	err error
}

func (o failingDirectOutbound) DialContext(context.Context, string, M.Socksaddr) (net.Conn, error) {
	return nil, o.err
}

type staticOutboundMgr struct {
	adapter.OutboundManager
	direct adapter.Outbound
}

func (m staticOutboundMgr) Outbound(tag string) (adapter.Outbound, bool) {
	if tag == "direct" {
		return m.direct, true
	}
	return nil, false
}

func TestGatewayRouteCoreConnectionHandlerCoalescesRepeatedTimeouts(t *testing.T) {
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	ctx := service.ContextWith[adapter.OutboundManager](context.Background(), staticOutboundMgr{
		direct: failingDirectOutbound{err: errors.New("dial tcp 203.0.113.10:443: i/o timeout")},
	})
	ctx = monitor.ContextWith(ctx, mgr)

	reg := sboutbound.NewRegistry()
	Register(reg)
	logger := &captureGatewayLogger{ContextLogger: log.NewNOPFactory().Logger()}
	out, err := reg.CreateOutbound(ctx, nil, logger, Tag, Type, &Options{
		DirectTag:              "direct",
		FinalPolicy:            "DIRECT",
		NoAvailableProxyPolicy: "DIRECT",
	})
	if err != nil {
		t.Fatalf("CreateOutbound: %v", err)
	}
	if err := out.(adapter.Lifecycle).Start(adapter.StartStateStart); err != nil {
		t.Fatalf("Start: %v", err)
	}
	defer out.(adapter.Lifecycle).Close()

	handler, ok := out.(adapter.ConnectionHandlerEx)
	if !ok {
		t.Fatal("routeOutbound must implement adapter.ConnectionHandlerEx")
	}

	meta := adapter.InboundContext{
		Inbound:     "easyproxy-tun",
		InboundType: "tun",
		Destination: M.ParseSocksaddrHostPort("203.0.113.10", 443),
	}
	for i := 0; i < 4; i++ {
		serverConn, clientConn := net.Pipe()
		handler.NewConnectionEx(context.Background(), serverConn, meta, nil)
		_ = serverConn.Close()
		_ = clientConn.Close()
	}

	logger.mu.Lock()
	emitted := len(logger.errors)
	logger.mu.Unlock()
	if emitted != 1 {
		t.Fatalf("expected 1 emitted core gateway ERROR for 4 identical timeouts, got %d: %v", emitted, logger.errors)
	}

	diag := mgr.ConnectionDiagnostics()
	if diag.TotalFailures != 4 || diag.SuppressedLogs != 3 || diag.BySource["core_gateway_conn"] != 4 || diag.ByCategory[monitor.ConnErrorIOTimeout] != 4 {
		t.Fatalf("unexpected gateway core diagnostics: %+v", diag)
	}
}
