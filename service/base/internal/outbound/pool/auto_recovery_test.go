package pool

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"

	"easy_proxies/internal/config"
	"easy_proxies/internal/monitor"
)

func TestAutoBlacklistRecoveryRestoresPreferredUS(t *testing.T) {
	p, add := recoveryPool(t)
	us := add("us", false, true)
	add("jp", false, false)
	p.options.Metadata = map[string]MemberMeta{"us": {CountryISO: "US"}, "jp": {CountryISO: "JP"}}
	d := &SelectionDirective{SelectionTiers: []config.SelectionTier{{Kind: "country", Country: "US"}, {Kind: "country", Country: "JP"}}}
	us.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	if got, err := p.pickMember("tcp", nil, d); err != nil || got == us {
		t.Fatalf("isolated US did not fall back: got=%v err=%v", got, err)
	}
	probeRecoverySuccesses(t, p, us, blacklistRecoverySuccesses)
	if us.shared.isBlacklisted(time.Now()) || !us.entry.Snapshot().EffectiveAvailable {
		t.Fatal("successful member health probes left authoritative TCP isolation active")
	}
	if got, err := p.pickMember("tcp", nil, d); err != nil || got != us {
		t.Fatalf("US preference did not recover: got=%v err=%v", got, err)
	}
}

func TestAutoBlacklistRecoveryPreservesTransportAndCounters(t *testing.T) {
	p, add := recoveryPool(t)
	m := add("recoverable", false, true)
	m.shared.recordFailure(context.DeadlineExceeded, 3, time.Hour, "other.test:443")
	m.shared.recordTransportFailure("udp", context.DeadlineExceeded, 1, time.Hour, "dns.test:53")
	udpUntil := m.shared.udp.blacklistedUntil
	m.shared.incActive()
	m.shared.addTraffic(12, 34)
	m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	probeRecoverySuccesses(t, p, m, blacklistRecoverySuccesses-1)
	if !m.shared.isBlacklisted(time.Now()) {
		t.Fatal("two results prematurely recovered isolation")
	}
	probeRecoverySuccesses(t, p, m, 1)
	if m.shared.isBlacklisted(time.Now()) || m.shared.failures != 0 || !m.shared.lastFailAt.IsZero() || len(m.shared.failedDests) != 0 {
		t.Fatal("authoritative TCP blacklist/failure cooldown survived recovery")
	}
	if !m.shared.udp.blacklisted || !m.shared.udp.blacklistedUntil.Equal(udpUntil) {
		t.Fatal("TCP health recovery cleared unrelated UDP isolation")
	}
	if snap := m.entry.Snapshot(); !snap.EffectiveAvailable || snap.TotalUpload != 12 || snap.TotalDownload != 34 || snap.ActiveConnections != 1 || snap.FailureCount < 1 {
		t.Fatalf("recovery changed history/accounting or missed monitor mirror: %+v", snap)
	}
	if _, isolated, _ := m.shared.recordFailure(context.DeadlineExceeded, 3, time.Hour, "new.test:443"); isolated {
		t.Fatal("old consecutive failures contaminated post-recovery threshold")
	}
}

func TestAutoBlacklistRecoveryFailureInterruptsAndBurstCannotRelease(t *testing.T) {
	p, add := recoveryPool(t)
	m := add("recoverable", false, true)
	var probeErr error
	m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, probeErr })
	probeRecoverySuccesses(t, p, m, 2)
	probeErr = context.DeadlineExceeded
	if _, err := p.monitor.Probe(context.Background(), m.entry.Snapshot().Tag); !errors.Is(err, probeErr) {
		t.Fatal(err)
	}
	probeErr = nil
	probeRecoverySuccesses(t, p, m, 1)
	for i := 0; i < 10; i++ {
		if _, err := p.monitor.Probe(context.Background(), m.entry.Snapshot().Tag); err != nil {
			t.Fatal(err)
		}
	}
	if !m.shared.isBlacklisted(time.Now()) || m.shared.recovery.successes != 1 {
		t.Fatal("failure did not interrupt recovery, or a rapid burst counted as independent")
	}
	probeRecoverySuccesses(t, p, m, 2)
	if m.shared.isBlacklisted(time.Now()) {
		t.Fatal("new uninterrupted evidence did not recover")
	}
}

func TestAutoBlacklistRecoveryConcurrentFailureCannotUnseal(t *testing.T) {
	p, add := recoveryPool(t)
	m := add("recoverable", false, true)
	m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	probeRecoverySuccesses(t, p, m, 2)
	started, finish := make(chan struct{}), make(chan struct{})
	var once sync.Once
	t.Cleanup(func() { once.Do(func() { close(finish) }) })
	m.entry.SetProbe(func(context.Context) (time.Duration, error) {
		close(started)
		<-finish
		return time.Millisecond, nil
	})
	m.shared.mu.Lock()
	m.shared.recovery.nextProbeAt = time.Time{}
	m.shared.mu.Unlock()
	done := make(chan error, 1)
	go func() { _, err := p.monitor.Probe(context.Background(), m.entry.Snapshot().Tag); done <- err }()
	<-started
	m.shared.recordFailure(context.DeadlineExceeded, 3, time.Hour, "new.test:443")
	once.Do(func() { close(finish) })
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if !m.shared.isBlacklisted(time.Now()) || m.entry.Snapshot().EffectiveAvailable || m.shared.recovery.successes != 0 {
		t.Fatal("in-flight success bypassed a new concurrent route failure")
	}
}

func TestAutoBlacklistRecoveryNeverReleasesIndefiniteIsolation(t *testing.T) {
	p, add := recoveryPool(t)
	m := add("indefinite", false, true)
	m.shared.blacklistedUntil = time.Time{}
	m.entry.Blacklist(time.Time{})
	m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
	probeRecoverySuccesses(t, p, m, 5)
	if _, err := p.pickMember("tcp", nil, nil); err == nil || !m.shared.isBlacklisted(time.Now()) {
		t.Fatal("indefinite isolation was automatically released")
	}
}

func TestAutoBlacklistRecoveryDoesNotTreatTrafficAsHealthEvidence(t *testing.T) {
	p, add := recoveryPool(t)
	m := add("traffic-only", false, true)
	for i := 0; i < 5; i++ {
		p.recordSuccess(m, "tcp", "business.test:443")
		m.entry.RecordSuccessWithLatency(time.Millisecond)
	}
	if !m.shared.isBlacklisted(time.Now()) || m.entry.Snapshot().EffectiveAvailable {
		t.Fatal("ordinary traffic or historical latency samples released isolation")
	}
	// A detached runtime's receipts must not touch the replacement monitor.
	previous := m.entry
	m.shared.detachEntry()
	m.shared.acceptRecoveryProbe(previous, monitor.ProbeResult{Healthy: true, Sequence: 100, CompletedAt: time.Now()})
	if !m.shared.isBlacklisted(time.Now()) {
		t.Fatal("detached callback released isolation")
	}
}

func probeRecoverySuccesses(t *testing.T, p *poolOutbound, member *memberState, count int) {
	t.Helper()
	for i := 0; i < count; i++ {
		// Advance only the synthetic spacing/baseline gates, never the monitor's
		// accepted receipts or failure sequences. No minute-long test sleeps.
		member.shared.mu.Lock()
		member.shared.recovery.after = time.Now().Add(-time.Minute)
		member.shared.recovery.nextProbeAt = time.Time{}
		member.shared.mu.Unlock()
		if _, err := p.monitor.Probe(context.Background(), member.entry.Snapshot().Tag); err != nil {
			t.Fatal(err)
		}
	}
}
