package monitor

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/log"
	M "github.com/sagernet/sing/common/metadata"
)

type captureCoreLogger struct {
	log.ContextLogger
	mu     sync.Mutex
	errors []string
	warns  []string
	debugs []string
}

func (l *captureCoreLogger) ErrorContext(_ context.Context, args ...any) {
	l.mu.Lock()
	l.errors = append(l.errors, fmt.Sprint(args...))
	l.mu.Unlock()
}

func (l *captureCoreLogger) WarnContext(_ context.Context, args ...any) {
	l.mu.Lock()
	l.warns = append(l.warns, fmt.Sprint(args...))
	l.mu.Unlock()
}

func (l *captureCoreLogger) DebugContext(_ context.Context, args ...any) {
	l.mu.Lock()
	l.debugs = append(l.debugs, fmt.Sprint(args...))
	l.mu.Unlock()
}

func TestCoreConnLoggerSeparatesCancellationAndCoalescesRepeatedTimeouts(t *testing.T) {
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	// Real synthetic local TCP socket timeout error.
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	defer ln.Close()
	go func() {
		if c, aErr := ln.Accept(); aErr == nil {
			defer c.Close()
			time.Sleep(150 * time.Millisecond)
		}
	}()
	c, err := net.DialTimeout("tcp", ln.Addr().String(), time.Second)
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	_ = c.SetReadDeadline(time.Now().Add(15 * time.Millisecond))
	_, timeoutErr := c.Read(make([]byte, 1))
	_ = c.Close()
	if timeoutErr == nil {
		t.Fatal("expected synthetic i/o timeout")
	}

	base := &captureCoreLogger{ContextLogger: log.NewNOPFactory().Logger()}
	guarded := NewCoreConnLogger(base, "core_gateway_conn", "", mgr)
	ctx := adapter.WithContext(context.Background(), &adapter.InboundContext{
		Destination: M.ParseSocksaddrHostPort("dead-dst.example", 443),
	})

	// 1) Normal context cancellation downgraded to Debug and counted separately.
	guarded.ErrorContext(ctx, fmt.Errorf("open connection to dead-dst.example:443: %w", context.Canceled))
	if len(base.errors) != 0 || len(base.debugs) != 1 {
		t.Fatalf("normal cancel should downgrade to Debug: errors=%v debugs=%v", base.errors, base.debugs)
	}

	// 2) 5 repeated real core open-connection timeouts -> 1 emitted ERROR, 4 suppressed, all 5 counted.
	for i := 0; i < 5; i++ {
		guarded.ErrorContext(ctx, fmt.Errorf("open connection to dead-dst.example:443 using outbound/easyproxy-gateway-route: %w", timeoutErr))
	}
	if len(base.errors) != 1 {
		t.Fatalf("expected 1 emitted core ERROR, got %d: %v", len(base.errors), base.errors)
	}
	if !strings.Contains(base.errors[0], "i/o timeout") {
		t.Fatalf("first core ERROR missing timeout detail: %q", base.errors[0])
	}

	diag := mgr.ConnectionDiagnostics()
	if diag.CancelledIgnored != 1 || diag.CancelledBySource["core_gateway_conn"] != 1 {
		t.Fatalf("unexpected cancellation counts: %+v", diag)
	}
	if diag.TotalFailures != 5 || diag.SuppressedLogs != 4 || diag.BySource["core_gateway_conn"] != 5 || diag.ByCategory[ConnErrorIOTimeout] != 5 {
		t.Fatalf("unexpected core failure counts: %+v", diag)
	}
	if len(diag.TopTargets) != 1 || diag.TopTargets[0].Key != "dead-dst.example:443" || diag.TopTargets[0].Count != 5 {
		t.Fatalf("unexpected TopTargets: %+v", diag.TopTargets)
	}
}

func TestCoreOutboundLoggerCoalescesProtocolWarningsAndPreservesAuth(t *testing.T) {
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	base := &captureCoreLogger{ContextLogger: log.NewNOPFactory().Logger()}
	guarded := NewCoreOutboundLogger(base, "hysteria2", "hy2-us-1", mgr)

	for i := 0; i < 4; i++ {
		guarded.Warn(errors.New("quic stream open: i/o timeout"))
	}
	if len(base.warns) != 1 {
		t.Fatalf("expected 1 emitted protocol WARN, got %d: %v", len(base.warns), base.warns)
	}

	// Upstream auth errors must never be suppressed.
	for i := 0; i < 2; i++ {
		guarded.Error(fmt.Errorf("%w: HTTP 407", ErrUpstreamAuthenticationRequired))
	}
	if len(base.errors) != 2 {
		t.Fatalf("auth errors must never be suppressed: got %d (%v)", len(base.errors), base.errors)
	}

	diag := mgr.ConnectionDiagnostics()
	if diag.BySource["outbound_hysteria2"] != 6 || diag.SuppressedLogs != 3 {
		t.Fatalf("unexpected protocol outbound diagnostics: %+v", diag)
	}
	if len(diag.TopMembers) != 1 || diag.TopMembers[0].Key != "hy2-us-1" || diag.TopMembers[0].Count != 6 {
		t.Fatalf("unexpected TopMembers: %+v", diag.TopMembers)
	}
}
