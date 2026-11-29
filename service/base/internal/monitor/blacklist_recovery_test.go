package monitor

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func recoveryMonitor(t *testing.T) (*Manager, *EntryHandle) {
	t.Helper()
	m, err := NewManager(Config{ProbeTarget: "tcp://127.0.0.1:1"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(m.Stop)
	h := m.Register(NodeInfo{Tag: "synthetic", URI: "test://synthetic"})
	h.Blacklist(time.Now().Add(24 * time.Hour))
	h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	return m, h
}

func TestRecoveryHandlerReceivesAcceptedProbePaths(t *testing.T) {
	for _, path := range []string{"manual", "generation", "quorum", "background"} {
		t.Run(path, func(t *testing.T) {
			m, h := recoveryMonitor(t)
			results := make(chan ProbeResult, 1)
			h.SetProbeResultHandler(func(r ProbeResult) { results <- r })
			var err error
			switch path {
			case "manual":
				_, err = m.Probe(context.Background(), "synthetic")
			case "generation":
				_, err = m.ProbeGeneration(context.Background(), 0, time.Second)
			case "quorum":
				_, err = m.ProbeGenerationAtLeast(context.Background(), 0, 1, time.Second)
			case "background":
				_, err = m.probeGenerationWithOptions(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), time.Second, generationProbeOptions{background: true})
			}
			if err != nil {
				t.Fatal(err)
			}
			select {
			case result := <-results:
				if !result.Healthy || result.Sequence == 0 || result.StartedAt.IsZero() || result.CompletedAt.Before(result.StartedAt) {
					t.Fatalf("invalid accepted receipt: %+v", result)
				}
			case <-time.After(time.Second):
				t.Fatal("accepted probe did not notify isolation owner")
			}
		})
	}
}

func TestRecoveryHandlerRejectsStaleOrCancelledResults(t *testing.T) {
	for _, kind := range []string{"generation", "disabled", "target", "callback", "newer-probe", "cancelled"} {
		t.Run(kind, func(t *testing.T) {
			m, h := recoveryMonitor(t)
			var calls atomic.Int32
			h.SetProbeResultHandler(func(ProbeResult) { calls.Add(1) })
			started, finish := make(chan struct{}), make(chan struct{})
			var once sync.Once
			t.Cleanup(func() { once.Do(func() { close(finish) }) })
			var invocations atomic.Int32
			h.SetProbe(func(context.Context) (time.Duration, error) {
				if invocations.Add(1) == 1 {
					close(started)
					<-finish // simulate a late network call ignoring cancellation
				}
				return time.Millisecond, nil
			})
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			done := make(chan error, 1)
			go func() { _, err := m.Probe(ctx, "synthetic"); done <- err }()
			<-started
			var wantCalls int32
			switch kind {
			case "generation":
				m.BeginReload()
				m.Register(NodeInfo{Tag: "synthetic", URI: "test://synthetic"})
			case "disabled":
				m.BeginReload()
				m.SweepStaleNodes() // disabled/deleted nodes are not registered
			case "target":
				if err := m.UpdateProbeTarget("tcp://127.0.0.1:2"); err != nil {
					t.Fatal(err)
				}
			case "callback":
				h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
			case "newer-probe":
				if _, err := m.Probe(context.Background(), "synthetic"); err != nil {
					t.Fatal(err)
				}
				wantCalls = 1
			case "cancelled":
				cancel()
			}
			once.Do(func() { close(finish) })
			err := <-done
			if !errors.Is(err, ErrStaleGeneration) && !(kind == "cancelled" && errors.Is(err, context.Canceled)) {
				t.Fatalf("late probe error=%v", err)
			}
			if calls.Load() != wantCalls || !h.Snapshot().Blacklisted {
				t.Fatal("stale result notified recovery owner or removed isolation")
			}
		})
	}
}

func TestClearBlacklistAfterProbeRejectsNewerState(t *testing.T) {
	for _, kind := range []string{"healthy", "traffic-failure", "auth-failure", "newer-probe", "new-deadline", "expired-receipt"} {
		t.Run(kind, func(t *testing.T) {
			m, h := recoveryMonitor(t)
			var result ProbeResult
			h.SetProbeResultHandler(func(r ProbeResult) { result = r })
			if _, err := m.Probe(context.Background(), "synthetic"); err != nil {
				t.Fatal(err)
			}
			until := h.Snapshot().BlacklistedUntil
			switch kind {
			case "traffic-failure":
				h.RecordFailure(context.DeadlineExceeded, "business.test:443")
			case "auth-failure":
				h.RecordFailure(ErrUpstreamAuthenticationRequired, "business.test:443")
			case "newer-probe":
				old := result
				_, _ = m.Probe(context.Background(), "synthetic")
				result = old
			case "new-deadline":
				h.Blacklist(until.Add(time.Hour))
			case "expired-receipt":
				result.CompletedAt = time.Now().Add(-2 * BlacklistRecoveryProbeInterval)
			}
			if got := h.ClearBlacklistAfterProbe(result, until); got != (kind == "healthy") {
				t.Fatalf("conditional recovery=%v for %s", got, kind)
			}
		})
	}
}

func TestBlacklistedBackgroundHealthRetestIsThrottled(t *testing.T) {
	m, h := recoveryMonitor(t)
	var calls atomic.Int32
	h.SetProbe(func(context.Context) (time.Duration, error) { calls.Add(1); return time.Millisecond, nil })
	for i := 0; i < 10; i++ {
		if _, err := m.probeGenerationWithOptions(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), time.Second, generationProbeOptions{background: true}); err != nil {
			t.Fatal(err)
		}
	}
	if calls.Load() != 1 {
		t.Fatalf("background burst made %d half-open network attempts", calls.Load())
	}
	h.ref.mu.Lock()
	h.ref.lastProbeAt = time.Now().Add(-BlacklistRecoveryProbeInterval)
	h.ref.mu.Unlock()
	if _, err := m.probeGenerationWithOptions(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), time.Second, generationProbeOptions{background: true}); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 2 {
		t.Fatal("cooldown prevented a new independent health retest")
	}
}

func TestBlacklistRecoveryThrottleDoesNotReplaceAuthCooldown(t *testing.T) {
	m, h := recoveryMonitor(t)
	h.SetProbe(func(context.Context) (time.Duration, error) { return 0, ErrUpstreamAuthenticationRequired })
	if _, err := m.Probe(context.Background(), "synthetic"); !errors.Is(err, ErrUpstreamAuthenticationRequired) {
		t.Fatal(err)
	}
	if shouldSkipBlacklistedBackgroundProbe(h.ref, 0, time.Now()) {
		t.Fatal("ordinary recovery throttle took ownership of authentication quarantine")
	}
	if !shouldSkipAuthFailedBackgroundProbe(h.ref, 0, time.Now(), defaultUpstreamAuthProbeCooldown) {
		t.Fatal("authentication quarantine lost its existing cooldown")
	}
}
