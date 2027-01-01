package monitor

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestClassifyConnectionErrorRemoteFailures(t *testing.T) {
	for _, tc := range []struct {
		err  error
		want string
	}{
		{errors.New("remote: circuit breaker open: connection_timeout for 192.0.2.1:443"), ConnErrorRemoteCircuit},
		{errors.New("read: remote: circuit breaker open: connection_refused for 192.0.2.1:443"), ConnErrorRemoteCircuit},
		{errors.New("circuit breaker open: local policy"), ConnErrorOther},
		{errors.New("all probe targets failed: a dial: unexpected status: 403 Forbidden | b dial: unexpected status: 403 Forbidden"), ConnErrorHTTPForbidden},
		{errors.New("unexpected CONNECT status 403 for example.invalid"), ConnErrorHTTPForbidden},
		{errors.New("unexpected HTTP status 502 from example.invalid"), ConnErrorHTTPGateway},
		{errors.New("unexpected status: 503"), ConnErrorHTTPGateway},
		{errors.New("unexpected status: 4030"), ConnErrorOther},
		{errors.New("unexpected status: 407 Proxy Authentication Required"), ConnErrorOther},
		{errors.New("tls handshake: x509: certificate signed by unknown authority"), ConnErrorTLSHandshake},
		{errors.New("tls handshake: i/o timeout"), ConnErrorIOTimeout},
		{errors.New("websocket: bad handshake"), ConnErrorBadHandshake},
		{errors.New("lookup example.invalid: no such host"), ConnErrorDNSLookup},
		{errors.New("dial tcp 192.0.2.1:502: unknown failure"), ConnErrorOther},
		{errors.New("remote: dial tcp 192.0.2.1:7680: connect: no route to host"), ConnErrorUnreachable},
		{errors.New("remote: dial tcp [2001:db8::1]:443: network is unreachable"), ConnErrorUnreachable},
		{&net.OpError{Op: "dial", Err: syscall.ENETUNREACH}, ConnErrorUnreachable},
		{syscall.EHOSTUNREACH, ConnErrorUnreachable},
		{errors.New("remote: dial tcp 192.0.2.1:7680: connect: connection refused"), ConnErrorRefused},
	} {
		if got := ClassifyConnectionError(tc.err); got != tc.want {
			t.Errorf("%v: got %q, want %q", tc.err, got, tc.want)
		}
	}
}

func TestClassifyConnectionErrorWithSyntheticSocketTimeoutAndRefused(t *testing.T) {
	// Synthetic local TCP socket read timeout -> io_timeout, not normal cancel.
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	defer ln.Close()

	accepted := make(chan net.Conn, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr == nil {
			accepted <- conn
		}
	}()

	client, err := net.DialTimeout("tcp", ln.Addr().String(), time.Second)
	if err != nil {
		t.Fatalf("dial local listener: %v", err)
	}
	defer client.Close()
	serverConn := <-accepted
	defer serverConn.Close()

	_ = client.SetReadDeadline(time.Now().Add(20 * time.Millisecond))
	buf := make([]byte, 1)
	_, timeoutErr := client.Read(buf)
	if timeoutErr == nil {
		t.Fatal("expected synthetic socket i/o timeout")
	}
	if got := ClassifyConnectionError(timeoutErr); got != ConnErrorIOTimeout {
		t.Fatalf("ClassifyConnectionError(timeout) = %q, want %q (err=%v)", got, ConnErrorIOTimeout, timeoutErr)
	}
	if IsNormalLocalCloseOrCancel(timeoutErr) {
		t.Fatalf("i/o timeout must not be classified as normal local close/cancel: %v", timeoutErr)
	}

	// Synthetic closed local port -> dial_refused.
	closedLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen closed probe: %v", err)
	}
	closedAddr := closedLn.Addr().String()
	_ = closedLn.Close()
	if _, refusedErr := net.DialTimeout("tcp", closedAddr, time.Second); refusedErr != nil {
		if got := ClassifyConnectionError(refusedErr); got != ConnErrorRefused && got != ConnErrorIOTimeout {
			t.Fatalf("ClassifyConnectionError(refused) = %q, err=%v", got, refusedErr)
		}
	}

	// Normal cancellation vs deadline exceeded vs remote EOF.
	canceledCtx, cancel := context.WithCancel(context.Background())
	cancel()
	if !IsNormalCancellation(canceledCtx, context.Canceled) {
		t.Fatal("canceled parent context must be treated as normal cancellation")
	}
	for _, fault := range []error{context.DeadlineExceeded, timeoutErr, io.EOF, io.ErrClosedPipe, syscall.ECONNRESET, errors.New("remote: context canceled"), errors.Join(context.Canceled, syscall.EPIPE)} {
		if IsNormalCancellation(canceledCtx, fault) || IsNormalLocalCloseOrCancel(fault) {
			t.Fatalf("masked independent fault: %v", fault)
		}
	}
	deadlineCtx, deadlineCancel := context.WithDeadline(context.Background(), time.Now().Add(-time.Second))
	defer deadlineCancel()
	if IsNormalCancellation(deadlineCtx, context.DeadlineExceeded) {
		t.Fatal("deadline exceeded must not be treated as normal cancellation")
	}
	if !IsNormalLocalCloseOrCancel(context.Canceled) || !IsNormalLocalCloseOrCancel(net.ErrClosed) {
		t.Fatal("context.Canceled and net.ErrClosed should be normal local close/cancel")
	}
	if IsNormalLocalCloseOrCancel(io.EOF) || IsNormalLocalCloseOrCancel(context.DeadlineExceeded) {
		t.Fatal("io.EOF and context.DeadlineExceeded must remain real failures")
	}
	if got := ClassifyConnectionError(ErrUpstreamAuthenticationRequired); got != ConnErrorUpstreamAuth {
		t.Fatalf("ClassifyConnectionError(407) = %q", got)
	}
}

func TestConnLogAggregatorPreservesFirstBurstCountsRolloverAndBounds(t *testing.T) {
	now := time.Date(2026, 11, 29, 12, 0, 0, 0, time.UTC)
	agg := NewConnLogAggregator(30*time.Second, 2, 4)
	agg.nowFn = func() time.Time { return now }

	keyA := ConnLogKey{Source: "pool_dial", Category: ConnErrorIOTimeout, Member: "n1", Destination: "a.example:443"}
	// 1st hit: always emitted immediately with 0 suppressed.
	d1 := agg.Observe(keyA)
	if !d1.Emit || d1.Suppressed != 0 {
		t.Fatalf("first hit = %+v, want emit with 0 suppressed", d1)
	}
	// Hits 2..4: suppressed (3 suppressed).
	for i := 0; i < 3; i++ {
		d := agg.Observe(keyA)
		if d.Emit {
			t.Fatalf("duplicate hit %d should be suppressed, got %+v", i+2, d)
		}
	}
	// Hit 5: burst checkpoint (burstEvery=4) emits with exact suppressed=3.
	d5 := agg.Observe(keyA)
	if !d5.Emit || d5.Suppressed != 3 {
		t.Fatalf("burst checkpoint = %+v, want emit with suppressed=3", d5)
	}

	// Hit 6..7 suppressed, then window rollover emits suppressed=2.
	if d := agg.Observe(keyA); d.Emit {
		t.Fatalf("hit 6 should suppress: %+v", d)
	}
	if d := agg.Observe(keyA); d.Emit {
		t.Fatalf("hit 7 should suppress: %+v", d)
	}
	now = now.Add(31 * time.Second)
	d8 := agg.Observe(keyA)
	if !d8.Emit || d8.Suppressed != 2 {
		t.Fatalf("window rollover = %+v, want emit with suppressed=2", d8)
	}

	// Bounded capacity (maxKeys=2): adding keyB then keyC must evict oldest and flush pending suppressed count.
	now = now.Add(time.Second)
	keyB := ConnLogKey{Source: "pool_dial", Category: ConnErrorIOTimeout, Member: "n2", Destination: "b.example:443"}
	_ = agg.Observe(keyB)
	_ = agg.Observe(keyA) // keyA has 1 suppressed, lastSeen now+1s
	now = now.Add(time.Second)
	_ = agg.Observe(keyB) // keyB has lastSeen now+2s (newer than keyA)

	keyC := ConnLogKey{Source: "pool_dial", Category: ConnErrorIOTimeout, Member: "n3", Destination: "c.example:443"}
	dc := agg.Observe(keyC)
	if !dc.Emit {
		t.Fatalf("new keyC should emit immediately: %+v", dc)
	}
	if len(agg.buckets) != 2 {
		t.Fatalf("aggregator exceeded maxKeys bound: got %d", len(agg.buckets))
	}
	if len(dc.Evicted) != 1 || dc.Evicted[0].Key != keyA || dc.Evicted[0].Suppressed != 1 {
		t.Fatalf("expected evicted keyA flush with suppressed=1, got %+v", dc.Evicted)
	}
}

func TestHandleDebugIncludesConnectionDiagnosticsAndPreservesLegacyFields(t *testing.T) {
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	entry := mgr.Register(NodeInfo{Tag: "us-1", Name: "US 1"})
	entry.RecordSuccessWithLatency(50 * time.Millisecond)

	mgr.RecordConnectionRetry()
	mgr.RecordConnectionRetry()
	mgr.RecordConnectionCanceled("pool_dial")
	timeoutErr := errors.New("dial tcp 198.51.100.1:443: i/o timeout")
	for i := 0; i < 4; i++ {
		mgr.ObserveConnectionFailure("pool_dial", "us-1", "secret:pass@target.example:443", timeoutErr, true)
	}

	srv := NewServer(Config{Password: "synthetic-debug-password"}, mgr, nil)
	defer close(srv.done)
	req := httptest.NewRequest(http.MethodGet, "/api/debug", nil)
	rec := httptest.NewRecorder()
	srv.handler.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized || strings.Contains(rec.Body.String(), "connection_diagnostics") {
		t.Fatal("unauthenticated debug data exposed")
	}
	req.Header.Set("Authorization", "Bearer synthetic-debug-password")
	rec = httptest.NewRecorder()
	srv.handler.ServeHTTP(rec, req)
	if strings.Contains(rec.Body.String(), "secret:pass") {
		t.Fatal("debug leaked target credentials")
	}

	if rec.Code != http.StatusOK {
		t.Fatalf("GET /api/debug status = %d", rec.Code)
	}
	var body struct {
		Nodes                 []map[string]any              `json:"nodes"`
		TotalCalls            int64                         `json:"total_calls"`
		TotalSuccess          int64                         `json:"total_success"`
		SuccessRate           float64                       `json:"success_rate"`
		ConnectionDiagnostics ConnectionDiagnosticsSnapshot `json:"connection_diagnostics"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("unmarshal /api/debug: %v", err)
	}
	if len(body.Nodes) != 1 || body.TotalSuccess != 1 || body.TotalCalls != 1 {
		t.Fatalf("legacy /api/debug fields altered: nodes=%d calls=%d success=%d", len(body.Nodes), body.TotalCalls, body.TotalSuccess)
	}
	diag := body.ConnectionDiagnostics
	if diag.TotalFailures != 4 || diag.SuppressedLogs != 3 || diag.RetryAttempts != 2 || diag.CancelledIgnored != 1 {
		t.Fatalf("unexpected connection_diagnostics counters: %+v", diag)
	}
	if diag.ByCategory[ConnErrorIOTimeout] != 4 || diag.BySource["pool_dial"] != 4 || diag.CancelledBySource["pool_dial"] != 1 {
		t.Fatalf("unexpected category/source breakdown: %+v", diag)
	}
	if len(diag.TopTargets) != 1 || diag.TopTargets[0].Key != "target.example:443" || diag.TopTargets[0].Count != 4 {
		t.Fatalf("top_targets should sanitize credentials and count accurately: %+v", diag.TopTargets)
	}
	if len(diag.TopMembers) != 1 || diag.TopMembers[0].Key != "us-1" || diag.TopMembers[0].Count != 4 {
		t.Fatalf("top_members mismatch: %+v", diag.TopMembers)
	}
}
