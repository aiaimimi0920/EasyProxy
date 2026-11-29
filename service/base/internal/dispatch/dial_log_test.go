package dispatch

import (
	"bufio"
	"context"
	"fmt"
	"net"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"

	"easy_proxies/internal/routerule"
)

type captureDispatchLogger struct {
	mu    sync.Mutex
	infos []string
	warns []string
}

func (l *captureDispatchLogger) Infof(format string, args ...any) {
	l.mu.Lock()
	l.infos = append(l.infos, fmt.Sprintf(format, args...))
	l.mu.Unlock()
}

func (l *captureDispatchLogger) Warnf(format string, args ...any) {
	l.mu.Lock()
	l.warns = append(l.warns, fmt.Sprintf(format, args...))
	l.mu.Unlock()
}

func TestDispatchConnectCoalescesRepeatedDialFailuresWithoutMasking502(t *testing.T) {
	// Allocate and close a local TCP port to trigger deterministic dial failure.
	closedLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen closed port: %v", err)
	}
	closedAddr := closedLn.Addr().String()
	_ = closedLn.Close()

	logger := &captureDispatchLogger{}
	engine := routerule.New(nil, routerule.PolicyDirect, nil)
	srv := NewServer(Config{
		Listen:      "127.0.0.1:0",
		DialTimeout: 500 * time.Millisecond,
	}, nil, engine, logger)
	if err := srv.Start(context.Background()); err != nil {
		t.Fatalf("Start: %v", err)
	}
	defer srv.Stop()

	srv.mu.RLock()
	listenAddr := srv.ln.Addr().String()
	srv.mu.RUnlock()

	for i := 0; i < 4; i++ {
		conn, err := net.DialTimeout("tcp", listenAddr, time.Second)
		if err != nil {
			t.Fatalf("dial dispatch #%d: %v", i, err)
		}
		_, _ = fmt.Fprintf(conn, "CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n", closedAddr, closedAddr)
		resp, err := http.ReadResponse(bufio.NewReader(conn), &http.Request{Method: http.MethodConnect})
		_ = conn.Close()
		if err != nil {
			t.Fatalf("read response #%d: %v", i, err)
		}
		if resp.StatusCode != http.StatusBadGateway {
			t.Fatalf("request #%d status = %d, want 502 (must not mask real failure)", i, resp.StatusCode)
		}
	}

	logger.mu.Lock()
	warns := append([]string(nil), logger.warns...)
	logger.mu.Unlock()
	if len(warns) != 1 {
		t.Fatalf("expected 1 emitted WARN for 4 identical CONNECT dial failures, got %d: %v", len(warns), warns)
	}
	if !strings.Contains(warns[0], "dispatch CONNECT") || !strings.Contains(warns[0], closedAddr) {
		t.Fatalf("unexpected first dial failure log: %q", warns[0])
	}

	// Normal cancellation must not emit a WARN dial failure.
	canceledCtx, cancel := context.WithCancel(context.Background())
	cancel()
	srv.dialLog.warnDialFailure(canceledCtx, logger, "dispatch CONNECT", "127.0.0.1", 443, routerule.PolicyDirect, context.Canceled)
	logger.mu.Lock()
	afterCancel := len(logger.warns)
	logger.mu.Unlock()
	if afterCancel != 1 {
		t.Fatalf("canceled dial should not emit WARN, got %d warns", afterCancel)
	}
}
