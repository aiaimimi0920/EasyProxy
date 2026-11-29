package pool

import (
	"time"

	"easy_proxies/internal/monitor"
)

const blacklistRecoverySuccesses = 3

type blacklistRecovery struct {
	after       time.Time
	sequence    uint64
	epoch       uint64
	failureSeq  int64
	successes   int
	nextProbeAt time.Time
}

// observe counts spaced, non-overlapping, accepted health invocations, not HTTP
// requests within one probe, traffic successes or restored historical samples.
func (r *blacklistRecovery) observe(result monitor.ProbeResult) bool {
	if result.Sequence <= r.sequence {
		return false
	}
	r.sequence = result.Sequence
	if !result.Healthy || result.StartFailureSeq != result.FailureSeq {
		r.successes = 0
		if result.CompletedAt.After(r.after) {
			r.after = result.CompletedAt
		}
		return false
	}
	if result.FailureSeq != r.failureSeq || result.Epoch != r.epoch {
		r.successes = 0
		r.nextProbeAt = time.Time{}
		r.failureSeq = result.FailureSeq
		r.epoch = result.Epoch
	}
	if !result.StartedAt.After(r.after) || result.StartedAt.Before(r.nextProbeAt) {
		return false
	}
	r.successes++
	r.nextProbeAt = result.CompletedAt.Add(monitor.BlacklistRecoveryProbeInterval)
	return r.successes >= blacklistRecoverySuccesses
}

func (s *sharedMemberState) acceptRecoveryProbe(entry *monitor.EntryHandle, result monitor.ProbeResult) {
	s.entryMu.Lock()
	defer s.entryMu.Unlock()
	if s.entry.Load() != entry || time.Since(result.CompletedAt) > monitor.BlacklistRecoveryProbeInterval {
		return // detached registry / replaced monitor binding
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	// Only finite automatic TCP isolation is recoverable here. In particular,
	// never use forceRelease: it also clears the unrelated UDP cooldown.
	if !s.blacklisted || s.blacklistedUntil.IsZero() || !s.recovery.observe(result) {
		return
	}
	if !entry.ClearBlacklistAfterProbe(result, s.blacklistedUntil) {
		return // a newer monitor failure or quarantine won the race
	}
	s.failures = 0
	s.lastFailAt = time.Time{}
	s.failedDests = nil
	s.blacklisted = false
	s.blacklistedUntil = time.Time{}
	s.recovery = blacklistRecovery{}
}
