package pool

import (
	"context"
	"testing"
	"time"

	"easy_proxies/internal/monitor"
)

func TestAutoBlacklistRecoveryLegacyPersistenceRequiresNewProof(t *testing.T) {
	p, mgr, shared := persistedStartPool(t)
	now := time.Now()
	restoreStartState(t, mgr, monitor.PersistedState{
		Blacklisted: true, BlacklistedUntil: now.Add(24 * time.Hour), FailureCount: 30,
		SuccessCount: 100, Available: true, InitialCheckDone: true,
		LastFailureAt: now.Add(-time.Hour), LastProbeSuccessAt: now.Add(-time.Minute),
		LastProbeAt: now.Add(-time.Minute), TotalUpload: 123,
	})
	startRestoredPool(t, p)
	m := p.members[0]
	m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	if !shared.isBlacklisted(time.Now()) || shared.recovery.successes != 0 {
		t.Fatal("legacy success counts/timestamps released restored isolation")
	}
	probeRecoverySuccesses(t, p, m, 2)
	shared.hydrateFromMonitor() // reload/reattachment cannot persist a partial streak
	if shared.recovery.successes != 0 || !shared.isBlacklisted(time.Now()) {
		t.Fatal("reload imported partial proof as durable recovery authority")
	}
	probeRecoverySuccesses(t, p, m, 2)
	if !shared.isBlacklisted(time.Now()) {
		t.Fatal("pre-reload successes leaked into recovery")
	}
	probeRecoverySuccesses(t, p, m, 1)
	snap := m.entry.Snapshot()
	if snap.Blacklisted || !snap.EffectiveAvailable || snap.TotalUpload != 123 {
		t.Fatalf("legacy isolation did not recover cleanly: %+v", snap)
	}
	// These are the existing durable fields saved by app.flushStatsToStore and
	// restored by boxmgr: neither a schema change nor recovery-counter migration.
	if !mgr.RestorePersistedState("test://restored", "", monitor.PersistedState{
		Blacklisted: snap.Blacklisted, BlacklistedUntil: snap.BlacklistedUntil,
		Available: snap.Available, InitialCheckDone: snap.InitialCheckDone,
		SuccessCount: snap.SuccessCount, TotalUpload: snap.TotalUpload,
	}) {
		t.Fatal("could not restore recovered durable state")
	}
	shared.hydrateFromMonitor()
	if shared.isBlacklisted(time.Now()) || !shared.blacklistedUntil.IsZero() {
		t.Fatal("recovered durable state resurrected isolation on hydration")
	}
}
