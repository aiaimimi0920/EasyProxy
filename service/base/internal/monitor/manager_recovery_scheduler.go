package monitor

import (
	"sort"
	"strings"
	"sync"
	"time"
)

// Bound each supplemental round to the existing automatic worker ceiling. This
// does not reset the full-probe timer or depend on an incoming business request.
const (
	blacklistRecoveryProbeBatch = 16
	nativeRecoveryInterval      = 15 * time.Minute
	nativeRecoveryBatch         = 2
)

func nativeUDPFamily(family string) bool {
	return strings.EqualFold(strings.TrimSpace(family), "hysteria2") || strings.EqualFold(strings.TrimSpace(family), "tuic")
}

func recoveryProbeTasks(tasks []generationProbeTask, generation Generation, now time.Time) []generationProbeTask {
	due := tasks[:0]
	var native []generationProbeTask
	nativeAvailable := false
	lastProbes := make(map[string]time.Time)
	for _, task := range tasks {
		e := task.entry
		e.mu.RLock()
		lastProbe := e.lastProbeAt
		eligible := e.reloadGen == generation && e.probe != nil && e.blacklist &&
			!e.upstreamAuthFailed && !e.until.IsZero() && now.Before(e.until) &&
			(lastProbe.IsZero() || !now.Before(lastProbe.Add(BlacklistRecoveryProbeInterval)))
		if !nativeAvailable && e.reloadGen == generation && !e.blacklist && !e.upstreamAuthFailed && nativeUDPFamily(e.info.ProtocolFamily) {
			checked := e.healthGen == generation && e.initialCheckDone
			nativeAvailable = (checked && e.available) || e.trafficProvenUsableLocked(now)
			if !nativeAvailable && checked && e.probe != nil && !lastProbe.IsZero() && !now.Before(lastProbe.Add(nativeRecoveryInterval)) {
				native = append(native, task)
				lastProbes[task.tag] = lastProbe
			}
		}
		e.mu.RUnlock()
		if eligible {
			due = append(due, task)
			lastProbes[task.tag] = lastProbe
		}
	}
	// Oldest first avoids permanently favoring a small alphabetic/latency subset
	// when more than one batch is isolated. Ties have deterministic tag ordering.
	oldest := func(batch []generationProbeTask, limit int) []generationProbeTask {
		sort.Slice(batch, func(i, j int) bool {
			left, right := lastProbes[batch[i].tag], lastProbes[batch[j].tag]
			if !left.Equal(right) {
				return left.Before(right)
			}
			return batch[i].tag < batch[j].tag
		})
		return batch[:min(limit, len(batch))]
	}
	due = oldest(due, blacklistRecoveryProbeBatch)
	// Never displace a blacklist retest or manufacture an alternative protocol.
	if spare := blacklistRecoveryProbeBatch - len(due); spare > 0 && !nativeAvailable && len(native) > 0 {
		due = append(due, oldest(native, min(spare, nativeRecoveryBatch))...)
	}
	return due
}

// A previous healthy snapshot isn't enough: require an accepted healthy probe
// in this tick before deferring another member of the same family.
func (e *entry) noteHealthyFamily(families *sync.Map) {
	e.mu.RLock()
	defer e.mu.RUnlock()
	if e.available && !e.blacklist && !e.upstreamAuthFailed {
		families.Store(e.info.ProtocolFamily, true)
	}
}

func (e *entry) deferTimeoutProbe(epoch uint64, interval time.Duration, now time.Time, families *sync.Map) bool {
	e.mu.RLock()
	defer e.mu.RUnlock()
	if interval <= 0 || interval > 3*time.Hour || e.probeTimeouts < 3 || e.timeoutEpoch != epoch ||
		e.available || e.upstreamAuthFailed || e.blacklist || e.active.Load() > 0 || e.trafficProvenUsableLocked(now) {
		return false
	}
	// At most one ordinary tick at a stable cadence. The half-interval margin
	// absorbs variations in queueing time without pushing out a second round.
	if now.Before(e.lastProbeAt) || now.Sub(e.lastProbeAt) >= interval+interval/2 {
		return false
	}
	switch e.info.ProtocolFamily {
	case "ss", "vmess", "vless":
		_, ok := families.Load(e.info.ProtocolFamily)
		return ok
	default:
		return false
	}
}
