package monitor

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"
)

type probeRoundRecorder struct {
	probeWarnRecorder
	infos []string
}

func (l *probeRoundRecorder) Info(args ...any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.infos = append(l.infos, fmt.Sprint(args...))
}

func TestProbeSchedulerReportsOnlyActiveRound(t *testing.T) {
	for _, kind := range []string{"startup-canceled", "recovery-canceled", "stale", "replaced", "deadline"} {
		t.Run(kind, func(t *testing.T) {
			m, h := recoveryMonitor(t)
			var log probeRoundRecorder
			m.SetLogger(&log)
			ctx := context.Background()
			generation, epoch := Generation(0), m.probeEpoch.Load()
			switch kind {
			case "startup-canceled":
				m.cancel()
				m.probeAllNodes(time.Second)
			case "recovery-canceled":
				var cancel context.CancelFunc
				ctx, cancel = context.WithCancel(ctx)
				defer cancel()
				h.SetProbe(func(context.Context) (time.Duration, error) {
					cancel()
					return 0, context.Canceled
				})
				epoch = m.probeEpoch.Load()
			case "stale":
				m.BeginReload()
			case "replaced":
				h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
			case "deadline":
				var cancel context.CancelFunc
				ctx, cancel = context.WithDeadline(ctx, time.Now().Add(-time.Second))
				defer cancel()
			}
			if kind != "startup-canceled" {
				m.probeAllNodesForGeneration(ctx, generation, 0, epoch, m.nextProbeSeq.Add(1), m.currentInitialProbeRev(), time.Second, generationProbeOptions{recoveryOnly: kind == "recovery-canceled"})
			}
			if len(log.infos) != 0 || h.Snapshot().FailureCount != 0 {
				t.Fatalf("invalid round completion or node failure: infos=%v warnings=%v", log.infos, log.lines)
			}
			if kind == "deadline" {
				if len(log.lines) != 1 || !strings.Contains(log.lines[0], "health check failed: context deadline exceeded") {
					t.Fatalf("missing round timeout: %v", log.lines)
				}
			} else if len(log.lines) != 0 {
				t.Fatalf("unexpected warnings: %v", log.lines)
			}
		})
	}
}

func TestProbeCooldownSkipsAreNotFailures(t *testing.T) {
	m, blacklisted := recoveryMonitor(t)
	if _, err := m.Probe(context.Background(), "synthetic"); err != nil {
		t.Fatal(err)
	}
	auth := m.Register(NodeInfo{Tag: "auth"})
	auth.SetProbe(func(context.Context) (time.Duration, error) { return 0, ErrUpstreamAuthenticationRequired })
	if _, err := m.Probe(context.Background(), "auth"); !errors.Is(err, ErrUpstreamAuthenticationRequired) {
		t.Fatalf("auth setup: %v", err)
	}
	m.Register(NodeInfo{Tag: "healthy"}).SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	m.Register(NodeInfo{Tag: "timeout"}).SetProbe(func(context.Context) (time.Duration, error) { return 0, context.DeadlineExceeded })
	var log probeRoundRecorder
	m.SetLogger(&log)
	m.probeAllNodesForGeneration(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), m.currentInitialProbeRev(), time.Second, generationProbeOptions{})
	if len(log.infos) != 1 || log.infos[0] != "health check completed: 1 available, 1 failed, 2 skipped" {
		t.Fatalf("unexpected round report: %v", log.infos)
	}
	// Only one node can succeed. Wait for all tasks rather than an early quorum.
	s, err := m.ProbeGenerationAtLeast(context.Background(), 0, 2, time.Second)
	if err != nil || s.Total != 4 || s.Completed != 2 || s.Available != 1 || s.Failed != 1 || s.Skipped != 2 {
		t.Fatalf("quorum summary: %+v err=%v", s, err)
	}
	if len(log.lines) != 2 {
		t.Fatalf("expected one real failure warning per round: %v", log.lines)
	}
	for _, line := range log.lines {
		if !strings.Contains(line, "by_category=map[deadline_exceeded:1]") {
			t.Fatalf("unexpected warning: %s", line)
		}
	}
	if auth.Snapshot().FailureCount != 1 || blacklisted.Snapshot().SuccessCount != 1 {
		t.Fatal("cooldown skips changed node health")
	}
}
