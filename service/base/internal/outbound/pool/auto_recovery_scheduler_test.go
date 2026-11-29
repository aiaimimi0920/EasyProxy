//go:build go1.25

package pool

import (
	"context"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"easy_proxies/internal/config"
	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

// Exercise the real startup/timer/receipt/selection path with virtual time,
// without shortening production cooldowns or making any network connections.
func TestBackgroundRecoveryAllTiersWithoutTraffic(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p, add := recoveryPool(t)
		defer p.monitor.Stop()
		if err := p.monitor.UpdateProbeTarget("tcp://127.0.0.1:1"); err != nil {
			t.Fatal(err)
		}
		var probes atomic.Int32
		var dials []string
		p.options.Metadata = make(map[string]MemberMeta)
		for _, country := range []string{"US", "SG", "JP"} {
			m := add(country, false, true)
			p.options.Metadata[country] = MemberMeta{CountryISO: country}
			m.outbound = tierRecordingOutbound{tag: country, calls: &dials}
			m.shared.recordTransportFailure("udp", context.DeadlineExceeded, 1, 24*time.Hour, "dns.test:53")
			m.entry.SetProbe(func(context.Context) (time.Duration, error) {
				probes.Add(1)
				return time.Millisecond, nil
			})
		}
		d := &SelectionDirective{SelectionTiers: []config.SelectionTier{{Kind: "country", Country: "US"}, {Kind: "country", Country: "SG"}}}
		ctx := WithDirective(context.Background(), d)
		if _, err := p.DialContext(ctx, "tcp", M.ParseSocksaddr("business.test:443")); err == nil || len(dials) != 0 || probes.Load() != 0 {
			t.Fatal("empty selection blindly dialed or probed an isolated member")
		}
		time.Sleep(time.Nanosecond) // startup evidence must be newer than isolation
		p.monitor.StartPeriodicHealthCheck(24*time.Hour, time.Second)
		synctest.Wait()
		if probes.Load() != 3 {
			t.Fatal("startup did not independently probe each isolated member")
		}
		for round := 1; round <= 2; round++ {
			time.Sleep(monitor.BlacklistRecoveryProbeInterval)
			synctest.Wait()
			if probes.Load() != int32(3*(round+1)) {
				t.Fatalf("background recovery waited for traffic or the 24h full-probe timer: probes=%d", probes.Load())
			}
			if round == 1 {
				if _, err := p.pickMember("tcp", nil, d); err == nil {
					t.Fatal("two successes released isolation")
				}
			}
		}
		selected, err := p.pickMember("tcp", nil, d)
		if err != nil || selected.tag != "US" || !selected.entry.Snapshot().EffectiveAvailable {
			t.Fatalf("fresh consecutive health did not restore selectable US: selected=%v err=%v", selected, err)
		}
		if _, err := p.pickMember("udp", nil, d); err == nil {
			t.Fatal("TCP recovery cleared independent UDP isolation")
		}
		d.Filter.Countries = []string{"DE"}
		if _, err := p.pickMember("tcp", nil, d); err == nil {
			t.Fatal("background recovery bypassed a hard country filter")
		}
		if len(dials) != 0 {
			t.Fatal("background recovery used business dialing")
		}
	})
}

func TestBackgroundRecoveryKeepsHealthyAlternatives(t *testing.T) {
	for _, country := range []string{"US", "SG", "JP"} {
		t.Run(country, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				p, add := recoveryPool(t)
				defer p.monitor.Stop()
				if err := p.monitor.UpdateProbeTarget("tcp://127.0.0.1:1"); err != nil {
					t.Fatal(err)
				}
				p.options.Metadata = make(map[string]MemberMeta)
				for _, iso := range []string{"US", "SG", "JP"} {
					m := add(iso, false, true)
					p.options.Metadata[iso] = MemberMeta{CountryISO: iso}
					m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
				}
				healthy := add("healthy", false, false)
				p.options.Metadata[healthy.tag] = MemberMeta{CountryISO: country}
				healthy.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
				d := &SelectionDirective{SelectionTiers: []config.SelectionTier{{Kind: "country", Country: "US"}, {Kind: "country", Country: "SG"}}}
				time.Sleep(time.Nanosecond)
				p.monitor.StartPeriodicHealthCheck(24*time.Hour, time.Second)
				synctest.Wait()
				for round := 0; round < 2; round++ {
					if got, err := p.pickMember("tcp", nil, d); err != nil || got != healthy {
						t.Fatalf("healthy %s fallback blocked by recovery: got=%v err=%v", country, got, err)
					}
					time.Sleep(monitor.BlacklistRecoveryProbeInterval)
					synctest.Wait()
				}
			})
		})
	}
}

func TestBackgroundRecoveryFailureResetsConsecutiveEvidence(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p, add := recoveryPool(t)
		defer p.monitor.Stop()
		if err := p.monitor.UpdateProbeTarget("tcp://127.0.0.1:1"); err != nil {
			t.Fatal(err)
		}
		m := add("US", false, true)
		var fail atomic.Bool
		m.entry.SetProbe(func(context.Context) (time.Duration, error) {
			if fail.Load() {
				return 0, context.DeadlineExceeded
			}
			return time.Millisecond, nil
		})
		time.Sleep(time.Nanosecond)
		p.monitor.StartPeriodicHealthCheck(24*time.Hour, time.Second)
		synctest.Wait()
		tick := func() { time.Sleep(monitor.BlacklistRecoveryProbeInterval); synctest.Wait() }
		tick() // two successes including startup
		fail.Store(true)
		tick()
		if m.shared.recovery.successes != 0 {
			t.Fatal("failed background probe did not reset recovery")
		}
		fail.Store(false)
		for i := 0; i < 2; i++ {
			tick()
			if _, err := p.pickMember("tcp", nil, nil); err == nil {
				t.Fatal("old success evidence survived a failed health probe")
			}
		}
		tick()
		if got, err := p.pickMember("tcp", nil, nil); err != nil || got != m {
			t.Fatalf("three new background successes did not restore selection: got=%v err=%v", got, err)
		}
	})
}

func TestBackgroundRecoveryOldProbeCannotCount(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p, add := recoveryPool(t)
		defer p.monitor.Stop()
		if err := p.monitor.UpdateProbeTarget("tcp://127.0.0.1:1"); err != nil {
			t.Fatal(err)
		}
		m := add("US", false, true)
		started, finish := make(chan struct{}), make(chan struct{})
		m.entry.SetProbe(func(context.Context) (time.Duration, error) {
			close(started)
			<-finish
			return time.Millisecond, nil
		})
		done := make(chan error, 1)
		go func() { _, err := p.monitor.Probe(context.Background(), m.entry.Snapshot().Tag); done <- err }()
		<-started
		time.Sleep(time.Nanosecond)
		m.shared.recordFailure(context.DeadlineExceeded, 1, 24*time.Hour, "new.test:443")
		close(finish)
		if err := <-done; err != nil {
			t.Fatal(err)
		}
		if m.shared.recovery.successes != 0 || !m.shared.isBlacklisted(time.Now()) {
			t.Fatal("probe predating a new failure counted toward recovery")
		}
		m.entry.SetProbe(func(context.Context) (time.Duration, error) { return time.Millisecond, nil })
		time.Sleep(time.Nanosecond)
		p.monitor.StartPeriodicHealthCheck(24*time.Hour, time.Second)
		time.Sleep(monitor.BlacklistRecoveryProbeInterval)
		synctest.Wait()
		if _, err := p.pickMember("tcp", nil, nil); err == nil {
			t.Fatal("startup / recent old probe bypassed spacing or inflated new evidence")
		}
		time.Sleep(monitor.BlacklistRecoveryProbeInterval)
		synctest.Wait()
		if got, err := p.pickMember("tcp", nil, nil); err != nil || got != m {
			t.Fatalf("new independent background evidence did not recover: got=%v err=%v", got, err)
		}
	})
}
