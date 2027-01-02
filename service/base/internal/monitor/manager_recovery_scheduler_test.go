package monitor

import (
	"context"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func recoveryTasks(m *Manager) []generationProbeTask {
	m.mu.RLock()
	defer m.mu.RUnlock()
	var tasks []generationProbeTask
	for tag, e := range m.nodes {
		e.mu.RLock()
		tasks = append(tasks, generationProbeTask{tag: tag, entry: e, probe: e.probe, probeRevision: e.probeRevision})
		e.mu.RUnlock()
	}
	return tasks
}

func TestBlacklistRecoveryBatchBoundAndFairness(t *testing.T) {
	m, first := recoveryMonitor(t)
	first.Blacklist(time.Time{})
	now := time.Now()
	for i := 0; i < 44; i++ {
		h := m.Register(NodeInfo{Tag: fmt.Sprintf("node-%02d", i)})
		h.Blacklist(now.Add(24 * time.Hour))
		h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	}
	seen := make(map[string]bool)
	for round := 0; round < 3; round++ {
		batch := recoveryProbeTasks(recoveryTasks(m), 0, now, defaultUpstreamAuthProbeCooldown)
		if len(batch) != blacklistRecoveryProbeBatch {
			t.Fatalf("round %d has %d tasks, want bounded batch %d", round, len(batch), blacklistRecoveryProbeBatch)
		}
		current := make(map[string]bool)
		for _, task := range batch {
			seen[task.tag] = true
			current[task.tag] = true
			task.entry.mu.Lock()
			task.entry.lastProbeAt = now
			task.entry.mu.Unlock()
		}
		for _, next := range recoveryProbeTasks(recoveryTasks(m), 0, now, defaultUpstreamAuthProbeCooldown) {
			if current[next.tag] {
				t.Fatal("already sampled node bypassed the per-node interval")
			}
		}
		now = now.Add(BlacklistRecoveryProbeInterval)
	}
	if len(seen) != 44 {
		t.Fatalf("batching starved candidates: sampled %d/44", len(seen))
	}
}

func TestBlacklistRecoveryTasksRespectIsolationBoundaries(t *testing.T) {
	for _, kind := range []string{"due", "recent", "auth", "indefinite", "expired", "healthy", "no-callback", "old-generation", "disabled"} {
		t.Run(kind, func(t *testing.T) {
			m, h := recoveryMonitor(t)
			now := time.Now()
			h.ref.mu.Lock()
			switch kind {
			case "recent":
				h.ref.lastProbeAt = now.Add(-BlacklistRecoveryProbeInterval + time.Second)
			case "auth":
				h.ref.upstreamAuthFailed = true
				h.ref.authProbeAt = now.Add(-24 * time.Hour) // even expired auth cooldown is not ours
			case "indefinite":
				h.ref.until = time.Time{}
			case "expired":
				h.ref.until = now.Add(-time.Second)
			case "healthy":
				h.ref.blacklist = false
			case "no-callback":
				h.ref.probe = nil
			case "old-generation":
				h.ref.reloadGen++
			}
			h.ref.mu.Unlock()
			if kind == "disabled" {
				m.BeginReload()
				m.SweepStaleNodes()
			}
			batch := recoveryProbeTasks(recoveryTasks(m), 0, now, defaultUpstreamAuthProbeCooldown)
			if got := len(batch) > 0; got != (kind == "due") {
				t.Fatalf("recovery eligible=%v for %s", got, kind)
			}
		})
	}
	if got := recoveryProbeTasks(nil, 0, time.Now(), defaultUpstreamAuthProbeCooldown); len(got) != 0 {
		t.Fatal("empty pool manufactured a recovery candidate")
	}
}

func TestBlacklistRecoverySubsetDoesNotCompleteInitialGate(t *testing.T) {
	m, _ := recoveryMonitor(t)
	m.probeAllNodesForGeneration(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), m.currentInitialProbeRev(), time.Second, generationProbeOptions{recoveryOnly: true})
	m.initialProbeMu.Lock()
	done := m.initialProbeDone
	m.initialProbeMu.Unlock()
	if done {
		t.Fatal("recovery subset falsely completed the full initial probe gate")
	}
}

func TestFullProbeSupersedesRecoverySubset(t *testing.T) {
	m, h := recoveryMonitor(t)
	started, fullResult := make(chan struct{}), make(chan struct{})
	memberResult := make(chan struct{}, 2)
	var calls, receipts atomic.Int32
	h.SetProbeResultHandler(func(ProbeResult) { receipts.Add(1); memberResult <- struct{}{} })
	h.SetProbe(func(ctx context.Context) (time.Duration, error) {
		if calls.Add(1) == 1 {
			close(started)
			<-ctx.Done()
			return 0, ctx.Err()
		}
		return time.Millisecond, nil
	})
	other := m.Register(NodeInfo{Tag: "healthy"})
	other.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	other.SetProbeResultHandler(func(ProbeResult) { close(fullResult) })
	if !m.startScheduledProbe(time.Second, generationProbeOptions{recoveryOnly: true}) {
		t.Fatal("recovery round did not start")
	}
	<-started
	if !m.startBackgroundProbe(time.Second) {
		t.Fatal("full round was swallowed by subset de-duplication")
	}
	select {
	case <-fullResult:
	case <-time.After(2 * time.Second):
		t.Fatal("full probe did not include the non-isolated member")
	}
	select {
	case <-memberResult:
	case <-time.After(2 * time.Second):
		t.Fatal("full probe did not replace the cancelled recovery result")
	}
	m.Stop() // drain callbacks before inspecting receipts
	if receipts.Load() != 1 || calls.Load() != 2 {
		t.Fatalf("cancelled subset published stale evidence: receipts=%d calls=%d", receipts.Load(), calls.Load())
	}
}

func TestBlacklistRecoveryDropsReplacedProbe(t *testing.T) {
	m, h := recoveryMonitor(t)
	started, finish := make(chan struct{}), make(chan struct{})
	var once sync.Once
	t.Cleanup(func() { once.Do(func() { close(finish) }) })
	var receipts atomic.Int32
	h.SetProbeResultHandler(func(ProbeResult) { receipts.Add(1) })
	h.SetProbe(func(context.Context) (time.Duration, error) {
		close(started)
		<-finish
		return time.Millisecond, nil
	})
	if !m.startScheduledProbe(time.Second, generationProbeOptions{recoveryOnly: true}) {
		t.Fatal("recovery round did not start")
	}
	<-started
	m.probeRoundMu.Lock()
	round := m.probeRound
	m.probeRoundMu.Unlock()
	h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	once.Do(func() { close(finish) })
	select {
	case <-round.done:
	case <-time.After(2 * time.Second):
		t.Fatal("replaced probe failed to drain")
	}
	if receipts.Load() != 0 || !h.Snapshot().Blacklisted {
		t.Fatal("old probe callback became recovery evidence")
	}
}
