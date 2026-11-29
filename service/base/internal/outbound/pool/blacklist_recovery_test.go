package pool

import (
	"testing"
	"time"

	"easy_proxies/internal/monitor"
)

func healthReceipt(sequence uint64, started time.Time) monitor.ProbeResult {
	return monitor.ProbeResult{
		Sequence: sequence, Epoch: 1, StartFailureSeq: 1, FailureSeq: 1,
		StartedAt: started, CompletedAt: started.Add(time.Second), Healthy: true,
	}
}

func TestBlacklistRecoveryRequiresIndependentSpacedSuccesses(t *testing.T) {
	base := time.Unix(1000, 0)
	r := blacklistRecovery{after: base}
	first := healthReceipt(1, base.Add(time.Second))
	if r.observe(first) || r.successes != 1 {
		t.Fatal("one health result released isolation")
	}
	if r.observe(first) || r.successes != 1 {
		t.Fatal("one receipt counted twice")
	}
	for seq := uint64(2); seq < 10; seq++ {
		if r.observe(healthReceipt(seq, first.StartedAt)) || r.successes != 1 {
			t.Fatal("overlapping/burst probes inflated recovery evidence")
		}
	}
	second := healthReceipt(10, r.nextProbeAt)
	if r.observe(second) || r.successes != 2 {
		t.Fatal("second independent success must remain isolated")
	}
	if r.observe(healthReceipt(9, r.nextProbeAt)) || r.successes != 2 {
		t.Fatal("out-of-order receipt counted")
	}
	if !r.observe(healthReceipt(11, r.nextProbeAt)) {
		t.Fatal("three independent spaced successes did not recover")
	}
}

func TestBlacklistRecoveryFailureAndTopologyChangesBreakStreak(t *testing.T) {
	for _, kind := range []string{"failed-probe", "concurrent-failure", "between-probes", "new-epoch"} {
		t.Run(kind, func(t *testing.T) {
			base := time.Unix(1000, 0)
			r := blacklistRecovery{after: base}
			r.observe(healthReceipt(1, base.Add(time.Second)))
			r.observe(healthReceipt(2, r.nextProbeAt))
			third := healthReceipt(3, r.nextProbeAt)
			switch kind {
			case "failed-probe":
				third.Healthy = false
			case "concurrent-failure":
				third.FailureSeq++ // failure occurred after this probe started
			case "between-probes":
				third.FailureSeq++
				third.StartFailureSeq++
			case "new-epoch":
				third.Epoch++
			}
			if r.observe(third) {
				t.Fatal("interrupted evidence released isolation")
			}
			if r.successes > 1 {
				t.Fatalf("old streak survived: %d", r.successes)
			}
		})
	}
}

func TestBlacklistRecoveryRejectsPreIsolationProbe(t *testing.T) {
	base := time.Unix(1000, 0)
	r := blacklistRecovery{after: base}
	stale := healthReceipt(1, base.Add(-time.Second))
	stale.CompletedAt = base.Add(time.Second)
	if r.observe(stale) || r.successes != 0 {
		t.Fatal("probe started before isolation counted toward recovery")
	}
}
