package monitor

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"testing"
	"time"
)

func runtimeInfo(tag, family string) NodeInfo {
	return NodeInfo{Tag: tag, URI: family + "://" + tag + ".invalid:443", ProtocolFamily: family,
		SourceKind: "proxy_uri", SourceRef: "manifest:proxy_runtime_node_12"}
}

func TestLocalDialBackoffTiersAndRecovery(t *testing.T) {
	m, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer m.Stop()
	n := runtimeInfo("slow", "vmess")
	h := m.Register(n)
	failed := fmt.Errorf("%w: %w", ErrRepeatedUpstreamDialTimeout, context.DeadlineExceeded)
	h.SetProbe(func(context.Context) (time.Duration, error) { return 0, failed })
	var peers sync.Map
	peers.Store("vmess", true)
	const interval = 3 * time.Hour
	for round, ticks := range []int{0, 1, 2, 3, 3} {
		if _, err := m.Probe(context.Background(), n.Tag); !errors.Is(err, failed) {
			t.Fatal(err)
		}
		at := h.Snapshot().LastProbeAt
		epoch := m.probeEpoch.Load()
		deferAt := func(elapsed time.Duration) bool {
			return h.ref.deferTimeoutProbe(epoch, interval, at.Add(elapsed), &peers)
		}
		if h.ref.deferTimeoutProbe(epoch, interval, at.Add(interval), new(sync.Map)) ||
			h.ref.deferTimeoutProbe(epoch+1, interval, at.Add(interval), &peers) || deferAt(-1) {
			t.Fatal("stale epoch, clock rollback or missing peer allowed deferral")
		}
		for tick := 1; tick <= 4; tick++ {
			if deferAt(time.Duration(tick)*interval) != (tick <= ticks) {
				t.Fatalf("round %d tick %d", round+1, tick)
			}
		}
		if s := h.Snapshot(); s.FailureCount != round+1 || s.EffectiveAvailable || !s.LastProbeAt.Equal(at) {
			t.Fatal("skip manufactured health evidence")
		}
		local := m.debugNodeHealth().Aggregator
		if local.Total != 1 || local.FirstHop != 1 || (local.Deferred == 1) != (ticks > 0) || []int{1, local.Tier1, local.Tier2, local.Tier3}[ticks] != 1 {
			t.Fatalf("bad local counters: %+v", local)
		}
	}
	h.SetActiveConnections(1)
	if h.ref.deferTimeoutProbe(m.probeEpoch.Load(), interval, time.Now(), &peers) {
		t.Fatal("deferred active node")
	}
	h.SetActiveConnections(0)
	h.RecordSuccess("traffic")
	if local := m.debugNodeHealth().Aggregator; local.FirstHop != 0 || local.Deferred != 0 {
		t.Fatal("traffic proof did not reset feedback")
	}
}

func TestLocalDialEvidenceScope(t *testing.T) {
	start := time.Now()
	failed := fmt.Errorf("%w: %w", ErrRepeatedUpstreamDialTimeout, context.DeadlineExceeded)
	for _, other := range []error{nil, context.DeadlineExceeded, context.Canceled, ErrUpstreamAuthenticationRequired,
		errors.New(failed.Error()), errors.Join(failed, errMixedProbe), errors.Join(failed, context.Canceled)} {
		e := entry{info: runtimeInfo("slow", "ss")}
		e.observeTimeoutLocked(1, start, failed)
		e.lastProbeAt = start
		e.observeTimeoutLocked(1, start, other)
		if e.fixedDialStreak != 0 {
			t.Fatalf("false first-hop evidence from %v", other)
		}
	}
	for _, ref := range []string{"manifest:proxy_guest_node_1", "manifest:proxy_runtime_node_", "manifest:proxy_runtime_node_1x"} {
		e := entry{info: runtimeInfo("slow", "ss")}
		e.info.SourceRef = ref
		e.observeTimeoutLocked(1, start, failed)
		if e.fixedDialStreak != 0 {
			t.Fatal("unmanaged node")
		}
	}
	e := entry{info: runtimeInfo("slow", "ss")}
	e.observeTimeoutLocked(1, start, failed)
	e.lastProbeAt = start
	e.observeTimeoutLocked(2, start, failed)
	if e.fixedDialStreak != 1 {
		t.Fatal("callback change inherited streak")
	}
	e.observeTimeoutLocked(2, start.Add(25*time.Hour), failed)
	if e.fixedDialStreak != 1 {
		t.Fatal("expired evidence")
	}
}

func TestLocalDialReloadRequiresFreshProbeAndSameURI(t *testing.T) {
	m, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer m.Stop()
	n := runtimeInfo("slow", "vless")
	for i := 0; i < 3; i++ {
		if i == 2 {
			n.URI += "?new=1"
		}
		gen := m.BeginReload()
		h := m.Register(n)
		h.SetProbe(func(context.Context) (time.Duration, error) {
			return 0, errors.Join(ErrRepeatedUpstreamDialTimeout, context.DeadlineExceeded)
		})
		if m.debugNodeHealth().Aggregator.FirstHop != 0 {
			t.Fatal("stale feedback before new probe")
		}
		s, err := m.ProbeGeneration(context.Background(), gen, time.Second)
		if err != nil || s.Failed != 1 || s.Skipped != 0 || (m.debugNodeHealth().Aggregator.Tier1 == 1) != (i == 1) {
			t.Fatalf("reload %d: %+v %v", i, s, err)
		}
	}
}

func TestLocalDialPeriodicBackoffStopsDuringFamilyOutage(t *testing.T) {
	m, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer m.Stop()
	// More healthy peers than workers ensure fresh evidence before the tail.
	const peers, unreachable = 18, 311
	outage := false
	for i := 0; i < peers; i++ {
		m.Register(runtimeInfo(fmt.Sprintf("peer-%d", i), "vmess")).SetProbe(func(context.Context) (time.Duration, error) {
			if outage {
				return 0, errors.New("peer unavailable")
			}
			return time.Millisecond, nil
		})
	}
	for i := 0; i < unreachable; i++ {
		m.Register(runtimeInfo(fmt.Sprintf("slow-%d", i), "vmess")).SetProbe(func(context.Context) (time.Duration, error) {
			return 0, errors.Join(ErrRepeatedUpstreamDialTimeout, context.DeadlineExceeded)
		})
	}
	for i := 0; i < 2; i++ {
		if s, err := m.ProbeGeneration(context.Background(), 0, time.Second); err != nil || s.Failed != unreachable || s.Available != peers {
			t.Fatalf("full round %+v: %v", s, err)
		}
	}
	periodic := func() ProbeSummary {
		s, err := m.probeGenerationWithOptions(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), time.Second,
			generationProbeOptions{background: true, periodicInterval: 3 * time.Hour})
		if err != nil {
			t.Fatal(err)
		}
		return s
	}
	if s := periodic(); s.Skipped != unreachable || s.Completed != peers || m.debugNodeHealth().Aggregator.Deferred != unreachable {
		t.Fatalf("unexpected periodic work: %+v", s)
	}
	outage = true
	if s := periodic(); s.Skipped != 0 || s.Failed != peers+unreachable || m.debugNodeHealth().Aggregator.Deferred != 0 {
		t.Fatalf("stale family evidence used: %+v", s)
	}
}

func TestLocalAuthRecoveryBoundaries(t *testing.T) {
	m, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer m.Stop()
	now := time.Now()
	const cooldown = 6 * time.Hour
	for i := 0; i < 10; i++ {
		n := runtimeInfo(fmt.Sprintf("auth-%d", i), "http")
		if i == 4 {
			n.SourceRef = "manifest:proxy_guest_node_1"
		}
		h := m.Register(n)
		h.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
		e := h.ref
		e.mu.Lock()
		e.upstreamAuthFailed = true
		e.initialCheckDone = true
		e.authProbeAt = now.Add(-cooldown)
		e.lastProbeAt = e.authProbeAt
		e.lastFail = e.authProbeAt
		e.lastProbeOK = now.Add(-7 * time.Hour)
		switch i {
		case 3:
			e.lastProbeOK = time.Time{}
		case 5:
			e.lastProbeAt = now // generic failure after 407
		case 6:
			e.authProbeGen = 1
		case 7:
			e.blacklist = true
		case 8:
			e.lastProbeOK = now.Add(-25 * time.Hour)
		case 9:
			e.lastFail = now // newer traffic rejection
		}
		e.mu.Unlock()
	}
	batch := func(at time.Time) []generationProbeTask { return recoveryProbeTasks(recoveryTasks(m), 0, at, cooldown) }
	if len(batch(now.Add(-time.Nanosecond))) != 0 {
		t.Fatal("early auth retry")
	}
	if b := batch(now); len(b) != 2 || b[0].tag != "auth-0" || b[1].tag != "auth-1" {
		t.Fatalf("bad recovery batch: %+v", b)
	}
	if l := m.debugNodeHealth().Aggregator; l.Auth != 9 || l.AuthPreviousOK != 8 {
		t.Fatalf("bad auth counters: %+v", l)
	}
	m.probeAllNodesForGeneration(context.Background(), 0, 0, m.probeEpoch.Load(), m.nextProbeSeq.Add(1), m.currentInitialProbeRev(), time.Second, generationProbeOptions{recoveryOnly: true})
	if l := m.debugNodeHealth().Aggregator; l.Available != 2 || l.Auth != 7 || m.initialProbeDone {
		t.Fatalf("wrong recovery: %+v", l)
	}
	if b := batch(now); len(b) != 1 || b[0].tag != "auth-2" {
		t.Fatalf("invalid eligibility: %+v", b)
	}
}
