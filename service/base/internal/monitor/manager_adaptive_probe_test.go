package monitor

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"testing"
	"time"
)

func TestNativeRecoveryOnlyDuringOutage(t *testing.T) {
	m, blacklisted := recoveryMonitor(t)
	blacklisted.Blacklist(time.Time{})
	now := time.Now()
	add := func(tag, family string, age time.Duration) *EntryHandle {
		h := m.Register(NodeInfo{Tag: tag, ProtocolFamily: family})
		h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
		h.ref.mu.Lock()
		h.ref.initialCheckDone = true
		h.ref.lastProbeAt = now.Add(-age)
		h.ref.mu.Unlock()
		return h
	}
	a := add("a", " Hysteria2 ", time.Hour)
	add("b", "tuic", 30*time.Minute)
	add("c", "tuic", nativeRecoveryInterval)
	add("recent", "tuic", time.Minute)
	add("other", "vmess", 2*time.Hour)
	add("auth", "tuic", 2*time.Hour).RecordFailure(ErrUpstreamAuthenticationRequired, "test")
	add("indefinite", "tuic", 2*time.Hour).Blacklist(time.Time{})
	pending := add("pending", "tuic", 2*time.Hour)
	pending.ref.mu.Lock()
	pending.ref.initialCheckDone = false
	pending.ref.mu.Unlock()
	batch := func() []generationProbeTask {
		return recoveryProbeTasks(recoveryTasks(m), 0, now, defaultUpstreamAuthProbeCooldown)
	}
	if due := batch(); len(due) != 2 || due[0].tag != "a" || due[1].tag != "b" {
		t.Fatalf("wrong recovery batch: %+v", due)
	}
	m.probeAllNodesForGeneration(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), m.currentInitialProbeRev(), time.Second, generationProbeOptions{recoveryOnly: true})
	if !a.Snapshot().EffectiveAvailable || len(batch()) != 0 || m.initialProbeDone {
		t.Fatal("native recovery did not stop on success or falsely completed the initial gate")
	}
}

func TestNativeRecoveryRespectsBlacklistCapacityAndTraffic(t *testing.T) {
	m, _ := recoveryMonitor(t)
	now := time.Now()
	h := m.Register(NodeInfo{Tag: "native", ProtocolFamily: "hysteria2"})
	h.SetProbe(func(context.Context) (time.Duration, error) { return 0, context.DeadlineExceeded })
	if _, err := m.Probe(context.Background(), "native"); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatal(err)
	}
	now = now.Add(20 * time.Minute)
	for i := 1; i < blacklistRecoveryProbeBatch; i++ {
		b := m.Register(NodeInfo{Tag: fmt.Sprint(i)})
		b.SetProbe(func(context.Context) (time.Duration, error) { return 0, nil })
		b.Blacklist(now.Add(time.Hour))
	}
	assertOnlyBlacklist := func(want int) {
		t.Helper()
		due := recoveryProbeTasks(recoveryTasks(m), 0, now, defaultUpstreamAuthProbeCooldown)
		if len(due) != want {
			t.Fatalf("got %d tasks, want %d", len(due), want)
		}
		for _, task := range due {
			if task.tag == "native" {
				t.Fatal("displaced a blacklist retest or ignored proven traffic")
			}
		}
	}
	assertOnlyBlacklist(blacklistRecoveryProbeBatch)
	m.Register(NodeInfo{Tag: "healthy", ProtocolFamily: "tuic"}).RecordSuccess("traffic")
	m.nodes["1"].clearBlacklist()
	assertOnlyBlacklist(blacklistRecoveryProbeBatch - 1)
}

func TestTimeoutDeferralNeedsFreshPeerAndExpires(t *testing.T) {
	m, isolated := recoveryMonitor(t)
	isolated.Blacklist(time.Time{})
	h := m.Register(NodeInfo{Tag: "slow", ProtocolFamily: "vmess"})
	h.SetProbe(func(context.Context) (time.Duration, error) { return 0, context.DeadlineExceeded })
	var families sync.Map
	epoch := m.probeEpoch.Load()
	for i := 0; i < 3; i++ {
		if _, err := m.Probe(context.Background(), "slow"); !errors.Is(err, context.DeadlineExceeded) {
			t.Fatal(err)
		}
	}
	at := h.Snapshot().LastProbeAt
	skip := func(epoch uint64, elapsed time.Duration) bool {
		return h.ref.deferTimeoutProbe(epoch, 3*time.Hour, at.Add(elapsed), &families)
	}
	families.Store("vless", true)
	if skip(epoch, 3*time.Hour) {
		t.Fatal("other families do not provide coverage")
	}
	families.Store("vmess", true)
	if !skip(epoch, 3*time.Hour) || skip(epoch, 6*time.Hour) || skip(epoch+1, 3*time.Hour) {
		t.Fatal("wrong period or topology")
	}
	h.RecordSuccess("traffic")
	if skip(epoch, 3*time.Hour) {
		t.Fatal("traffic success did not clear timeout history")
	}
}

func TestPeriodicTimeoutSkipsDoNotCountAsFailures(t *testing.T) {
	m, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer m.Stop()
	// More healthy tasks than workers guarantee that the same family has a
	// fresh success before a failed node can be considered for deferral.
	for i := 0; i < 18; i++ {
		h := m.Register(NodeInfo{Tag: fmt.Sprint(i), ProtocolFamily: "ss"})
		h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	}
	slow := m.Register(NodeInfo{Tag: "timeout", ProtocolFamily: "ss"})
	slow.SetProbe(func(context.Context) (time.Duration, error) { return 0, context.DeadlineExceeded })
	full := func() {
		s, err := m.ProbeGeneration(context.Background(), 0, time.Second)
		if err != nil || s.Failed != 1 || s.Available != 18 || s.Skipped != 0 {
			t.Fatalf("full probe %+v: %v", s, err)
		}
	}
	for i := 0; i < 3; i++ {
		full()
	}
	s, err := m.probeGenerationWithOptions(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), time.Second, generationProbeOptions{background: true, periodicInterval: time.Hour})
	if err != nil || s.Skipped != 1 || s.Completed != 18 || s.Failed != 0 || slow.Snapshot().FailureCount != 3 {
		t.Fatalf("periodic probe %+v: %v", s, err)
	}
	full()
}
