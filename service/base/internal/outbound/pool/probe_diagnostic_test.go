package pool

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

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
