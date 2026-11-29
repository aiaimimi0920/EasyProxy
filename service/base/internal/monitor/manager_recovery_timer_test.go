//go:build go1.25

package monitor

import (
	"context"
	"fmt"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

func TestRecoveryTimerBatchesWithoutResettingFullSchedule(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		m, err := NewManager(Config{ProbeTarget: "tcp://127.0.0.1:1"})
		if err != nil {
			t.Fatal(err)
		}
		defer m.Stop()
		var healthyCalls, recoveryCalls atomic.Int32
		healthy := m.Register(NodeInfo{Tag: "healthy"})
		healthy.SetProbe(func(context.Context) (time.Duration, error) {
			healthyCalls.Add(1)
			return time.Millisecond, nil
		})
		m.StartPeriodicHealthCheck(4*time.Minute, time.Second)
		var counters []*atomic.Int32
		for i := 0; i < 44; i++ {
			h := m.Register(NodeInfo{Tag: fmt.Sprintf("node-%02d", i)})
			h.Blacklist(time.Now().Add(24 * time.Hour))
			counter := &atomic.Int32{}
			counters = append(counters, counter)
			h.SetProbe(func(context.Context) (time.Duration, error) {
				counter.Add(1)
				recoveryCalls.Add(1)
				return time.Millisecond, nil
			})
		}
		synctest.Wait()
		for i := 1; i <= 3; i++ {
			time.Sleep(BlacklistRecoveryProbeInterval)
			synctest.Wait()
			if recoveryCalls.Load() != int32(i*blacklistRecoveryProbeBatch) || healthyCalls.Load() != 1 {
				t.Fatalf("timer batch/eligibility changed: recovery=%d healthy=%d", recoveryCalls.Load(), healthyCalls.Load())
			}
		}
		for _, counter := range counters {
			if counter.Load() == 0 {
				t.Fatal("bounded timer starved an isolated node")
			}
		}
		time.Sleep(time.Minute)
		synctest.Wait()
		if healthyCalls.Load() != 2 {
			t.Fatal("supplemental recovery postponed the regular full-probe timer")
		}
		m.Stop()
		synctest.Wait()
		before := recoveryCalls.Load()
		time.Sleep(5 * time.Minute)
		synctest.Wait()
		if recoveryCalls.Load() != before {
			t.Fatal("recovery timer outlived monitor cancellation")
		}
	})
}

func TestRecoveryTimerStartsWithEmptyPool(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		m, err := NewManager(Config{ProbeTarget: "tcp://127.0.0.1:1"})
		if err != nil {
			t.Fatal(err)
		}
		defer m.Stop()
		m.StartPeriodicHealthCheck(24*time.Hour, time.Second)
		time.Sleep(2 * time.Minute)
		synctest.Wait()
		var calls atomic.Int32
		h := m.Register(NodeInfo{Tag: "later"})
		h.Blacklist(time.Now().Add(24 * time.Hour))
		h.SetProbe(func(context.Context) (time.Duration, error) { calls.Add(1); return time.Millisecond, nil })
		time.Sleep(BlacklistRecoveryProbeInterval)
		synctest.Wait()
		if calls.Load() != 1 || !h.Snapshot().Blacklisted {
			t.Fatal("empty startup stopped recovery scheduling, or one probe released isolation")
		}
	})
}
