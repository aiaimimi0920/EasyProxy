package builder

import (
	"errors"
	"fmt"
	"log"
	"net/url"
	"strings"
	"testing"

	"easy_proxies/internal/config"
)

// Keep callers serial. Redirect the standard logger only during the synchronous build.
func captureBuilderLogs(t *testing.T, run func()) string {
	t.Helper()
	var output strings.Builder
	previous := log.Writer()
	log.SetOutput(&output)
	defer log.SetOutput(previous)
	run()
	text := output.String()
	for _, marker := range []string{"private-", "://", "invalid URL escape", "node-one", "easyproxy", "shared-secret"} {
		if strings.Contains(text, marker) {
			t.Fatalf("builder log exposed synthetic private data or error detail (%q)", marker)
		}
	}
	return text
}

func TestBuildLogsBoundedHybridSummary(t *testing.T) {
	cfg := multiPortBuildConfig(false)
	cfg.Mode = "hybrid"
	cfg.LogLevel = "trace"
	cfg.Listener.Username, cfg.Listener.Password = "private-user", "private-pass"
	cfg.MultiPort.Username, cfg.MultiPort.Password = "private-multi", "private-multi-pass"
	cfg.ExtraListeners = []config.ExtraListenerConfig{
		{Port: 22328, Username: "private-extra", Password: "private-extra-pass", PoolMode: "private-mode\n"},
		{Port: 0},
		{Port: 22324},
	}
	for i := 0; i < 100; i++ {
		cfg.Nodes = append(cfg.Nodes,
			config.NodeConfig{Name: "private-bad", URI: "socks5://private-bad:private-pass@example.org:1080/%zz", Port: 65535},
			config.NodeConfig{Name: fmt.Sprintf("private-node-%d", i), URI: "socks5://private-ok:private-pass@127.0.0.1:1080", Port: uint16(26000 + i)},
		)
	}
	text := captureBuilderLogs(t, func() {
		opts, err := Build(cfg)
		if err != nil {
			t.Fatal(err)
		}
		if got := len(opts.Inbounds); got != 104 {
			t.Fatalf("inbounds = %d, want 1 pool + 2 extra + 101 multi", got)
		}
	})
	if strings.Count(text, "\n") != 2 || len(text) > 512 {
		t.Fatal("expected one bounded warning and one bounded build summary")
	}
	for _, want := range []string{
		"100/201 nodes failed and were skipped", "first positions (1-based)=[2 4 6 8 10]",
		"mode=hybrid nodes=101/201", "pool_port=22323",
		"extra_listeners=2 extra_port_min=22324 extra_port_max=22328",
		"multi_listeners=101 multi_port_min=25001 multi_port_max=26099",
	} {
		if !strings.Contains(text, want) {
			t.Errorf("missing diagnostic %q", want)
		}
	}
}

func TestBuildLogsDispatchInsteadOfOmittedPool(t *testing.T) {
	cfg := localServerBuildConfig()
	text := captureBuilderLogs(t, func() {
		if _, err := Build(cfg); err != nil {
			t.Fatal(err)
		}
	})
	if !strings.Contains(text, "mode=pool nodes=1/1 dispatch_port=32323") || strings.Contains(text, "pool_port=") {
		t.Fatal("expected the dispatch port and no plain pool port")
	}
}

func TestBuildLogsAllSkippedWithoutSuccess(t *testing.T) {
	cfg := multiPortBuildConfig(false)
	cfg.Nodes[0].URI = "private-scheme://private-user@invalid"
	text := captureBuilderLogs(t, func() {
		if _, err := Build(cfg); !errors.Is(err, ErrNoValidNodes) {
			t.Fatalf("expected ErrNoValidNodes, got %v", err)
		}
	})
	if !strings.Contains(text, "1/1 nodes failed and were skipped") || strings.Contains(text, "mode=") {
		t.Fatal("expected a skip warning without a build summary")
	}
}

func TestECHFallbackLogsNoQueryOrResolverError(t *testing.T) {
	// Empty name before '+' fails validation before any network request.
	query := url.Values{"security": {"tls"}, "ech": {"+https://private-doh.invalid/dns?key=private-token"}}
	text := captureBuilderLogs(t, func() {
		opts, err := buildTLSOptions(query, false)
		if err != nil || opts == nil || opts.ECH == nil || !opts.ECH.Enabled {
			t.Fatal("ECH should remain enabled with runtime DNS fallback")
		}
	})
	if !strings.Contains(text, "falling back to runtime DNS") {
		t.Fatal("missing ECH fallback warning")
	}
}
