package monitor

import (
	"fmt"
	"net/http/httptest"
	"testing"
	"time"

	"easy_proxies/internal/config"
)

func TestProxyCompatPrunesExcessInactiveLeasesWhilePreservingActive(t *testing.T) {
	state := newProxyCompatState()
	state.storeLease(&proxyCompatLeaseState{
		Lease: proxyCompatLease{
			ID:        "lease-active-1",
			Status:    "active",
			CreatedAt: "2026-12-19T00:00:00Z",
		},
		SelectedNodeTag: "us-1",
	})
	for i := 0; i < maxRetainedInactiveCompatLeases+40; i++ {
		id := fmt.Sprintf("lease-rel-%04d", i)
		ts := fmt.Sprintf("2026-12-19T01:%02d:%02dZ", i/60, i%60)
		state.storeLease(&proxyCompatLeaseState{
			Lease: proxyCompatLease{
				ID:         id,
				Status:     "released",
				CreatedAt:  ts,
				ReleasedAt: ts,
			},
		})
	}

	leases, _, _, _ := state.snapshot()
	if len(leases) != maxRetainedInactiveCompatLeases+1 {
		t.Fatalf("retained leases = %d; want %d", len(leases), maxRetainedInactiveCompatLeases+1)
	}
	if _, ok := state.readLease("lease-active-1"); !ok {
		t.Fatal("active lease was pruned")
	}
	if _, ok := state.readLease("lease-rel-0000"); ok {
		t.Fatal("oldest released lease was not pruned")
	}
}

func TestProxyCompatPrefersNonCloudflareRestrictedNodeForOpenAIService(t *testing.T) {
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	ech := mgr.Register(NodeInfo{
		Tag:                  "ech-fast",
		Name:                 "ECH Fast",
		Mode:                 "pool",
		ListenAddress:        "127.0.0.1",
		Port:                 22323,
		CloudflareRestricted: true,
	})
	ech.RecordSuccessWithLatency(20 * time.Millisecond)
	ech.MarkInitialCheckDone(true)

	std := mgr.Register(NodeInfo{
		Tag:                  "us-std",
		Name:                 "US Standard",
		Mode:                 "pool",
		ListenAddress:        "127.0.0.1",
		Port:                 22323,
		CloudflareRestricted: false,
	})
	std.RecordSuccessWithLatency(120 * time.Millisecond)
	std.MarkInitialCheckDone(true)

	srv := NewServer(Config{ProxyUsername: "easyproxy", ProxyPassword: "pw"}, mgr, nil)
	runtimeCfg := &config.Config{Mode: "pool"}
	runtimeCfg.Listener.Port = 22323
	runtimeCfg.Listener.Protocol = "mixed"
	runtimeCfg.Listener.Username = "easyproxy"
	runtimeCfg.Listener.Password = "pw"
	runtimeCfg.Routing.Enabled = true
	srv.SetConfig(runtimeCfg)
	req := httptest.NewRequest("POST", "http://127.0.0.1:29888/proxy/leases/checkout", nil)
	cand, _, err := srv.resolveProxyCompatCandidate(req, proxyCompatCheckoutRequest{
		HostID:               "python-register-orchestration-codex_openai_account_task-1",
		RequireDedicatedNode: true,
		Metadata: map[string]string{
			"serviceKey": "register-orchestration:codex_openai_account_task",
			"stage":      "registration",
		},
	})
	if err != nil {
		t.Fatalf("resolveProxyCompatCandidate() error = %v", err)
	}
	if cand.Snapshot.Tag != "us-std" {
		t.Fatalf("selected node = %q; want us-std instead of Cloudflare-restricted ECH node", cand.Snapshot.Tag)
	}
}
