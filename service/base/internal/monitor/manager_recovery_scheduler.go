package monitor

import (
	"sort"
	"strings"
	"sync"
	"time"

	"easy_proxies/internal/config"
)

// Bound each supplemental round to the existing automatic worker ceiling. This
// does not reset the full-probe timer or depend on an incoming business request.
const (
	blacklistRecoveryProbeBatch = 16
	nativeRecoveryInterval      = 15 * time.Minute
	nativeRecoveryBatch         = 2
	authRecoveryBatch           = 2
)

func nativeUDPFamily(family string) bool {
	return strings.EqualFold(strings.TrimSpace(family), "hysteria2") || strings.EqualFold(strings.TrimSpace(family), "tuic")
}

func recoveryProbeTasks(tasks []generationProbeTask, generation Generation, now time.Time, authCooldown time.Duration) []generationProbeTask {
	due := tasks[:0]
	var native, auth []generationProbeTask
	nativeAvailable := false
	lastProbes := make(map[string]time.Time)
	for _, task := range tasks {
		e := task.entry
		e.mu.RLock()
		lastProbe := e.lastProbeAt
		if e.authRecoveryDueLocked(generation, now, authCooldown) {
			auth = append(auth, task)
			lastProbes[task.tag] = lastProbe
		}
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
	if spare := blacklistRecoveryProbeBatch - len(due); spare > 0 && len(auth) > 0 {
		due = append(due, oldest(auth, min(spare, authRecoveryBatch))...)
	}
	return due
}

// A 3h tick may arrive just before the 6h quarantine expires. Give a recently
// working HTTP node one supplemental opportunity after expiry, not a retry
// loop: a different failure consumes it and a new 407 restarts the cooldown.
func (e *entry) authRecoveryDueLocked(generation Generation, now time.Time, cooldown time.Duration) bool {
	return e.upstreamAuthFailed && !e.blacklist && e.probe != nil && e.reloadGen == generation &&
		e.authProbeGen == generation && !e.authProbeAt.IsZero() && e.lastProbeAt.Equal(e.authProbeAt) &&
		!e.lastFail.After(e.authProbeAt) && cooldown > 0 && !now.Before(e.authProbeAt.Add(cooldown)) &&
		!e.lastProbeOK.IsZero() && e.lastProbeOK.Before(e.authProbeAt) && now.Sub(e.lastProbeOK) <= 24*time.Hour &&
		(e.info.ProtocolFamily == "http" || e.info.ProtocolFamily == "https") &&
		config.IsManagedRuntimeNode(e.info.SourceKind, e.info.SourceRef)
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
