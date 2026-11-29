package monitor

import "time"

// BlacklistRecoveryProbeInterval bounds automatic half-open checks and prevents
// rapid/manual probe bursts from being counted as independent recovery evidence.
const BlacklistRecoveryProbeInterval = time.Minute

// ProbeResult is emitted only after generation, target epoch, callback revision,
// round ownership and invocation-order checks accept a real health probe.
// It is deliberately not persisted: historical health cannot release isolation.
type ProbeResult struct {
	Sequence        uint64
	Epoch           uint64
	FailureSeq      int64
	StartFailureSeq int64
	StartedAt       time.Time
	CompletedAt     time.Time
	Healthy         bool
}

func (e *entry) beginProbeResult() ProbeResult {
	e.mu.RLock()
	defer e.mu.RUnlock()
	return ProbeResult{StartedAt: time.Now(), StartFailureSeq: e.lastFailureSeq}
}

// SetProbeResultHandler binds the owner of runtime isolation to accepted health
// results. The handler runs without entry.mu, but under the generation read lock;
// it must not call back into Manager or replace probe topology.
func (h *EntryHandle) SetProbeResultHandler(fn func(ProbeResult)) {
	if h == nil || h.ref == nil {
		return
	}
	h.ref.mu.Lock()
	h.ref.probeResultHandler = fn
	h.ref.mu.Unlock()
}

// ClearBlacklistAfterProbe conditionally clears only the monitor mirror. The
// shared-state owner must serialize this with its own failure state and clear
// that authority too. New failures or blacklist changes invalidate the receipt.
func (h *EntryHandle) ClearBlacklistAfterProbe(result ProbeResult, until time.Time) bool {
	if h == nil || h.ref == nil || !result.Healthy {
		return false
	}
	e := h.ref
	e.mu.Lock()
	defer e.mu.Unlock()
	if !e.blacklist || e.until.IsZero() || !e.until.Equal(until) ||
		e.lastProbeSeq != result.Sequence || e.lastFailureSeq != result.FailureSeq ||
		result.StartFailureSeq != result.FailureSeq || !e.available || e.upstreamAuthFailed ||
		time.Since(result.CompletedAt) > BlacklistRecoveryProbeInterval {
		return false
	}
	e.blacklist = false
	e.until = time.Time{}
	return true
}

func shouldSkipBlacklistedBackgroundProbe(e *entry, generation Generation, now time.Time) bool {
	if e == nil {
		return false
	}
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.reloadGen == generation && e.blacklist && !e.upstreamAuthFailed && !e.until.IsZero() &&
		now.Before(e.until) && !e.lastProbeAt.IsZero() &&
		now.Before(e.lastProbeAt.Add(BlacklistRecoveryProbeInterval))
}
