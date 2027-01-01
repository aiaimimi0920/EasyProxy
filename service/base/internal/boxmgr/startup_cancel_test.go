package boxmgr

import (
	"context"
	"errors"
	"testing"
	"time"

	"easy_proxies/internal/monitor"
)

func TestShutdownInterruptsInitialProbeAndAvailabilityWait(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m := &Manager{logger: defaultLogger{}, monitorCfg: monitor.Config{ProbeTargets: []string{"https://probe.invalid"}}}
	if err := m.PrepareMonitor(ctx); err != nil {
		t.Fatal(err)
	}
	defer m.Close()
	started := make(chan struct{})
	h := m.monitorMgr.Register(monitor.NodeInfo{Tag: "unreachable"})
	h.SetProbe(func(ctx context.Context) (time.Duration, error) {
		close(started)
		<-ctx.Done()
		return 0, ctx.Err()
	})
	done := make(chan error, 1)
	go func() {
		m.monitorMgr.StartPeriodicHealthCheck(time.Hour, 10*time.Second)
		done <- m.waitForHealthCheck(ctx, time.Minute, 1)
	}()
	select {
	case <-started:
		cancel()
	case <-time.After(2 * time.Second):
		t.Fatal("initial probe not started")
	}
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) || h.Snapshot().InitialCheckDone {
			t.Fatalf("cancellation must not mark the node failed: %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("shutdown blocked on initial health checks")
	}
}
