package boxmgr

import (
	"context"
	"errors"
	"testing"

	"easy_proxies/internal/builder"
	"easy_proxies/internal/config"
	"easy_proxies/internal/monitor"
)

func TestCreateBoxIsolatesNodeRejectedBySingBoxConstructor(t *testing.T) {
	disabled := false
	cfg := &config.Config{
		Mode: "pool",
		Listener: config.ListenerConfig{
			Address:  "127.0.0.1",
			Port:     0,
			Protocol: "mixed",
		},
		Management: config.ManagementConfig{
			Enabled: &disabled,
		},
		Routing: config.RoutingConfig{
			Enabled: true,
		},
		Nodes: []config.NodeConfig{
			{
				// Passes URI parsing in builder, but rejected by sing-box shadowsocks 2022 PSK length check.
				Name: "bad-ss2022-psk",
				URI:  "ss://MjAyMi1ibGFrZTMtYWVzLTEyOC1nY206c2hvcnQ@198.51.100.10:8388#bad-ss2022-psk",
			},
			{
				Name: "good-socks",
				URI:  "socks5://127.0.0.1:41080#good-socks",
			},
		},
	}

	mgr := New(cfg, monitor.Config{Enabled: false})
	if err := mgr.PrepareMonitor(context.Background()); err != nil {
		t.Fatalf("PrepareMonitor() error = %v", err)
	}

	inst, err := mgr.createBox(context.Background(), cfg)
	if err != nil {
		t.Fatalf("createBox() failed instead of isolating invalid node: %v", err)
	}
	defer inst.Close()

	if len(cfg.Nodes) != 1 || cfg.Nodes[0].Name != "good-socks" {
		t.Fatalf("surviving nodes = %+v; want only good-socks", cfg.Nodes)
	}
}

func TestCreateBoxReturnsErrNoValidNodesWhenAllNodesRejectedBySingBox(t *testing.T) {
	disabled := false
	cfg := &config.Config{
		Mode: "pool",
		Listener: config.ListenerConfig{
			Address:  "127.0.0.1",
			Port:     0,
			Protocol: "mixed",
		},
		Management: config.ManagementConfig{
			Enabled: &disabled,
		},
		Routing: config.RoutingConfig{
			Enabled: true,
		},
		Nodes: []config.NodeConfig{
			{
				Name: "bad-ss2022-1",
				URI:  "ss://MjAyMi1ibGFrZTMtYWVzLTEyOC1nY206c2hvcnQ@198.51.100.11:8388#bad-ss2022-1",
			},
		},
	}

	mgr := New(cfg, monitor.Config{Enabled: false})
	if err := mgr.PrepareMonitor(context.Background()); err != nil {
		t.Fatalf("PrepareMonitor() error = %v", err)
	}

	inst, err := mgr.createBox(context.Background(), cfg)
	if inst != nil {
		_ = inst.Close()
	}
	if !errors.Is(err, builder.ErrNoValidNodes) {
		t.Fatalf("createBox() error = %v; want ErrNoValidNodes", err)
	}
}
