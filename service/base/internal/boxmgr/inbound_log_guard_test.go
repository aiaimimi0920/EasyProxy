package boxmgr

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/adapter/inbound"
	sboutbound "github.com/sagernet/sing-box/adapter/outbound"
	"github.com/sagernet/sing-box/include"
	"github.com/sagernet/sing-box/log"
	"github.com/sagernet/sing-box/option"
	M "github.com/sagernet/sing/common/metadata"
)

type captureInboundLogger struct {
	log.ContextLogger
	mu     sync.Mutex
	errors []string
	debugs []string
}

func (l *captureInboundLogger) ErrorContext(_ context.Context, args ...any) {
	l.mu.Lock()
	l.errors = append(l.errors, fmt.Sprint(args...))
	l.mu.Unlock()
}

func (l *captureInboundLogger) DebugContext(_ context.Context, args ...any) {
	l.mu.Lock()
	l.debugs = append(l.debugs, fmt.Sprint(args...))
	l.mu.Unlock()
}

func TestHTTPInboundGuardDowngradesNormalEOFAndCoalescesRepeatedTimeouts(t *testing.T) {
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	registry := inbound.NewRegistry()
	registerAuthRedactingInbounds(registry)
	logger := &captureInboundLogger{ContextLogger: log.NewNOPFactory().Logger()}
	ctx := monitor.ContextWith(context.Background(), mgr)

	instance, err := registry.Create(ctx, nil, logger, "http-in", "http", &option.HTTPMixedInboundOptions{})
	if err != nil {
		t.Fatalf("create http inbound: %v", err)
	}
	injectable := instance.(adapter.TCPInjectableInbound)

	// 1) Synthetic client connects and closes immediately (normal EOF) -> Debug only, no Error.
	serverConn, clientConn := net.Pipe()
	_ = clientConn.Close()
	injectable.NewConnectionEx(ctx, serverConn, adapter.InboundContext{Source: M.ParseSocksaddr("127.0.0.1:41001")}, nil)
	_ = serverConn.Close()

	if len(logger.errors) != 0 {
		t.Fatalf("normal client EOF logged as ERROR: %v", logger.errors)
	}
	if len(logger.debugs) == 0 {
		t.Fatal("normal client EOF was not logged at DEBUG")
	}

	// 2) Repeated real synthetic TCP read i/o timeouts -> 1st logged at ERROR, repeats coalesced.
	for i := 0; i < 4; i++ {
		ln, listenErr := net.Listen("tcp", "127.0.0.1:0")
		if listenErr != nil {
			t.Fatalf("listen: %v", listenErr)
		}
		accepted := make(chan net.Conn, 1)
		go func() {
			if c, aErr := ln.Accept(); aErr == nil {
				accepted <- c
			}
		}()
		client, dialErr := net.DialTimeout("tcp", ln.Addr().String(), time.Second)
		if dialErr != nil {
			_ = ln.Close()
			t.Fatalf("dial: %v", dialErr)
		}
		srvConn := <-accepted
		_ = srvConn.SetReadDeadline(time.Now().Add(15 * time.Millisecond))
		injectable.NewConnectionEx(ctx, srvConn, adapter.InboundContext{Source: M.ParseSocksaddr("127.0.0.1:41002")}, nil)
		_ = srvConn.Close()
		_ = client.Close()
		_ = ln.Close()
	}

	if len(logger.errors) != 1 {
		t.Fatalf("expected 1 emitted ERROR for 4 identical inbound timeouts, got %d: %v", len(logger.errors), logger.errors)
	}
	if !strings.Contains(logger.errors[0], "i/o timeout") {
		t.Fatalf("first inbound error lost timeout context: %q", logger.errors[0])
	}

	diag := mgr.ConnectionDiagnostics()
	if diag.CancelledIgnored != 1 || diag.CancelledBySource["inbound_http"] != 1 {
		t.Fatalf("expected 1 normal inbound_http cancellation, got %+v", diag)
	}
	if diag.TotalFailures != 4 || diag.SuppressedLogs != 3 || diag.BySource["inbound_http"] != 4 || diag.ByCategory[monitor.ConnErrorIOTimeout] != 4 {
		t.Fatalf("unexpected inbound diagnostics: %+v", diag)
	}

	// 3) Auth failure is never suppressed and always redacted.
	guarded := newInboundGuardLogger(logger, "http", mgr)
	for i := 0; i < 2; i++ {
		guarded.ErrorContext(ctx, errors.New("process connection from 127.0.0.1:9999: http: authentication failed, password=secret-value"))
	}
	if len(logger.errors) != 3 {
		t.Fatalf("auth failures must never be suppressed: got %d total errors (%v)", len(logger.errors), logger.errors)
	}
	for _, msg := range logger.errors[1:] {
		if strings.Contains(msg, "secret-value") || !strings.Contains(msg, "[REDACTED]") {
			t.Fatalf("auth failure was not redacted: %q", msg)
		}
	}
}

func TestWrappedRegistriesGuardInboundAndOutboundLoggers(t *testing.T) {
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	ctx := monitor.ContextWith(context.Background(), mgr)
	inReg := wrapInboundRegistry(include.InboundRegistry())
	inLogger := &captureInboundLogger{ContextLogger: log.NewNOPFactory().Logger()}
	inInst, err := inReg.Create(ctx, nil, inLogger, "http-in", "http", &option.HTTPMixedInboundOptions{})
	if err != nil {
		t.Fatalf("wrapped inbound Create: %v", err)
	}
	serverConn, clientConn := net.Pipe()
	_ = clientConn.Close()
	inInst.(adapter.TCPInjectableInbound).NewConnectionEx(ctx, serverConn, adapter.InboundContext{Source: M.ParseSocksaddr("127.0.0.1:41010")}, nil)
	_ = serverConn.Close()
	if len(inLogger.errors) != 0 {
		t.Fatalf("wrapped inbound registry logged normal EOF as ERROR: %v", inLogger.errors)
	}
	if diag := mgr.ConnectionDiagnostics(); diag.CancelledBySource["inbound_http"] != 1 {
		t.Fatalf("wrapped inbound registry did not record normal EOF cancellation: %+v", diag)
	}

	baseOutReg := sboutbound.NewRegistry()
	var capturedLogger log.ContextLogger
	sboutbound.Register[struct{}](baseOutReg, "fake-proto", func(_ context.Context, _ adapter.Router, l log.ContextLogger, tag string, _ struct{}) (adapter.Outbound, error) {
		capturedLogger = l
		return nil, nil
	})
	outReg := wrapOutboundRegistry(baseOutReg)
	outLogger := &captureInboundLogger{ContextLogger: log.NewNOPFactory().Logger()}
	if _, err := outReg.CreateOutbound(ctx, nil, outLogger, "proto-node-1", "fake-proto", &struct{}{}); err != nil {
		t.Fatalf("wrapped outbound CreateOutbound(fake-proto): %v", err)
	}
	if capturedLogger == nil {
		t.Fatal("wrapped outbound did not pass logger to constructor")
	}
	for i := 0; i < 3; i++ {
		capturedLogger.ErrorContext(ctx, errors.New("dial tcp 203.0.113.2:443: i/o timeout"))
	}
	if len(outLogger.errors) != 1 {
		t.Fatalf("wrapped protocol outbound should coalesce duplicate timeouts to 1 ERROR, got %d: %v", len(outLogger.errors), outLogger.errors)
	}
	if diag := mgr.ConnectionDiagnostics(); diag.BySource["outbound_fake-proto"] != 3 || diag.SuppressedLogs != 2 {
		t.Fatalf("wrapped protocol outbound did not record diagnostics: %+v", diag)
	}
}
