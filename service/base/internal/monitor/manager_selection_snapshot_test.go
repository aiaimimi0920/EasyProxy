package monitor

import (
	"errors"
	"reflect"
	"testing"
	"time"
)

func TestSelectionSnapshotOmitsOnlyDiagnosticHistory(t *testing.T) {
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(mgr.Stop)
	h := mgr.Register(NodeInfo{Tag: "node", SourceRef: "feed"})
	h.ref.mu.Lock()
	h.ref.firstSeenAt = time.Now().Add(-3 * time.Hour)
	h.ref.mu.Unlock()
	h.RecordSuccessWithLatency(12 * time.Millisecond)
	h.RecordSuccess("target.example:443")
	h.ApplyUsageReportSuccess()
	h.Blacklist(time.Now().Add(-time.Second))
	slim := h.SelectionSnapshot()
	full := h.Snapshot()
	if slim.Timeline != nil || len(full.Timeline) != 2 || slim.Blacklisted || !slim.LongLived || !slim.TrafficProvenUsable {
		t.Fatalf("unexpected selection snapshot or history: %+v, events=%d", slim, len(full.Timeline))
	}
	full.Timeline[0].Error = "mutated"
	if mgr.Snapshot()[0].Timeline[0].Error != "" {
		t.Fatal("debug snapshot retained a live timeline reference")
	}
	full.Timeline = nil
	// The two reads use different timestamps.
	full.Uptime, full.UptimeSeconds = slim.Uptime, slim.UptimeSeconds
	if !reflect.DeepEqual(slim, full) {
		t.Fatalf("selection snapshot differs from debug snapshot: %+v, %+v", slim, full)
	}
	h.RecordFailure(ErrUpstreamAuthenticationRequired, "target.example:443")
	if got := h.SelectionSnapshot(); !got.UpstreamAuthFailed || got.EffectiveAvailable || got.LongLived {
		t.Fatalf("authentication rejection did not invalidate health: %+v", got)
	}
	var missing *EntryHandle
	if !reflect.DeepEqual(missing.SelectionSnapshot(), Snapshot{}) {
		t.Fatal("missing entries must return an empty snapshot")
	}
}

func TestSelectionStatesShareCurrentHealthAndMembership(t *testing.T) {
	var mgr *Manager
	if sources, secondary := mgr.SelectionStates(); sources != nil || secondary != nil {
		t.Fatal("pools without a monitor must not get selection hints")
	}
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(mgr.Stop)
	good := mgr.Register(NodeInfo{Tag: "good", SourceRef: " feed ", ProtocolFamily: "vless", NodeMode: "ws"})
	bad := mgr.Register(NodeInfo{Tag: "bad", SourceRef: "feed", ProtocolFamily: "vless", NodeMode: "tls"})
	mgr.Register(NodeInfo{Tag: "untracked", ProtocolFamily: "vless"})
	good.RecordSuccess("target.example:443")
	bad.MarkInitialCheckDone(false)
	bad.RecordFailure(errors.New("tls handshake: EOF"), "")
	sources, secondary := mgr.SelectionStates()
	if !reflect.DeepEqual(sources, mgr.SourceSelectionStates()) || !reflect.DeepEqual(secondary, mgr.SecondarySelectionStates()) {
		t.Fatal("combined states differ from standalone reads")
	}
	if s := sources["feed"]; len(sources) != 1 || s.TotalNodes != 2 || s.HealthyNodes != 1 || s.StructuralFailures != 1 || s.Penalty != 45 || s.Excluded {
		t.Fatalf("unexpected source health: %+v", sources)
	}
	modeKey := SecondarySelectionStateKey("feed", SelectionDimensionNodeMode, "tls")
	protocolKey := SecondarySelectionStateKey("feed", SelectionDimensionProtocolFamily, "vless")
	if len(secondary) != 3 || !secondary[modeKey].Excluded || secondary[protocolKey].HealthyNodes != 1 || secondary[protocolKey].Excluded {
		t.Fatalf("unexpected secondary health: %+v", secondary)
	}
	bad.RecordSuccessWithLatency(time.Millisecond)
	next, groups := mgr.SelectionStates()
	if next["feed"].HealthyNodes != 2 || groups[modeKey].Excluded || !secondary[modeKey].Excluded {
		t.Fatal("recovery must update fresh reads only")
	}
	mgr.BeginReload()
	mgr.Register(NodeInfo{Tag: "bad", URI: "replacement", SourceRef: "replacement", ProtocolFamily: "tuic"})
	mgr.SweepStaleNodes()
	bad.RecordSuccessWithLatency(time.Millisecond)
	next, groups = mgr.SelectionStates()
	if len(next) != 1 || len(groups) != 1 || next["replacement"].TotalNodes != 1 || next["replacement"].HealthyNodes != 0 {
		t.Fatalf("selection inherited previous generation health: %+v, %+v", next, groups)
	}
}
