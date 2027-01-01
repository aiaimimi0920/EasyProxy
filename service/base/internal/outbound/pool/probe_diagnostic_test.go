package pool

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

func TestTargetTimeoutClassification(t *testing.T) {
	p := new(poolOutbound)
	targets := []monitor.ProbeTargetSpec{
		{Scheme: "tcp", Dst: M.ParseSocksaddr("one.invalid:443")},
		{Scheme: "tcp", Dst: M.ParseSocksaddr("two.invalid:443")},
	}
	for _, tc := range []struct {
		err     error
		timeout bool
	}{
		{&net.OpError{Op: "dial", Err: os.ErrDeadlineExceeded}, true},
		{context.DeadlineExceeded, true}, {errors.New("i/o timeout"), false}, {context.Canceled, false},
	} {
		_, err := p.runProbeTargets(context.Background(), &timeoutDialOutbound{err: tc.err}, targets)
		if err == nil || errors.Is(err, context.DeadlineExceeded) != tc.timeout || !strings.Contains(err.Error(), "two.invalid") {
			t.Fatalf("wrong classification for %v: %v", tc.err, err)
		}
	}
	ctx, progress := monitor.WithProbeProgress(context.Background())
	progress.Failed(errors.New("unexpected HTTP status 403"))
	_, err := p.runProbeTargets(ctx, &timeoutDialOutbound{err: os.ErrDeadlineExceeded}, targets)
	if err == nil || errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("mixed failures considered pure timeouts: %v", err)
	}
}

func TestDeniedFirstResponseDoesNotSendWarmRequest(t *testing.T) {
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		if calls.Add(1) == 1 {
			w.WriteHeader(403)
			return
		}
		w.WriteHeader(204)
	}))
	defer srv.Close()
	conn, err := net.Dial("tcp", srv.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_, err = httpProbeTargetContext(context.Background(), conn, monitor.ProbeTargetSpec{Scheme: "http", Host: "probe.invalid"})
	if err == nil || !strings.Contains(err.Error(), "403") || calls.Load() != 1 {
		t.Fatalf("calls=%d: %v", calls.Load(), err)
	}
}

func TestStalledTLSReportsPhase(t *testing.T) {
	client, server := net.Pipe()
	defer client.Close()
	defer server.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	ctx, progress := monitor.WithProbeProgress(ctx)
	_, err := httpProbeTargetContext(ctx, client, monitor.ProbeTargetSpec{Scheme: "https", Host: "probe.invalid"})
	if err == nil {
		t.Fatal("unexpected success")
	}
	progress.Failed(err)
	err = progress.Failure(ctx, "failed")
	if !errors.Is(err, context.DeadlineExceeded) || !strings.Contains(err.Error(), "tls handshake") {
		t.Fatal(err)
	}
}

func TestProbeDiagnosticsOmitRawURLAndRemoteStatusText(t *testing.T) {
	target := monitor.ProbeTargetSpec{
		Original: "https://private-user@probe.example/private-path?token=private-query",
		Scheme:   "https", Host: "probe.example", Port: 443, Path: "/private-path?token=private-query",
		Dst: M.ParseSocksaddr("probe.example:443"),
	}
	check := func(err error, want string) {
		t.Helper()
		if err == nil || !strings.Contains(err.Error(), want) || strings.Contains(err.Error(), "private-") {
			t.Fatalf("diagnostic %v; want %q without private data", err, want)
		}
	}
	check(validateProbeStatus(target, 403), "403")
	auth := validateProbeStatus(target, 407)
	check(auth, "407")
	if !errors.Is(auth, monitor.ErrUpstreamAuthenticationRequired) {
		t.Fatalf("lost 407 classification: %v", auth)
	}
	p := new(poolOutbound)
	_, err := p.runProbeTargets(context.Background(), failingOutbound{}, []monitor.ProbeTargetSpec{target})
	check(err, "probe.example:443")

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		conn, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Errorf("hijack: %v", err)
			return
		}
		defer conn.Close()
		fmt.Fprint(conn, "HTTP/1.1 private-response\r\n\r\n")
	}))
	defer server.Close()
	addr := server.Listener.Addr().String()
	_, err = p.runProbeTargetsViaHTTPProxy(context.Background(), addr, []monitor.ProbeTargetSpec{target})
	check(err, "CONNECT")
	conn, err := net.Dial("tcp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	target.Scheme = "http"
	_, err = httpProbeTargetContext(context.Background(), conn, target)
	check(err, "status")
}
