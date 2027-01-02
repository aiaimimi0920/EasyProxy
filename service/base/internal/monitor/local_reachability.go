package monitor

import (
	"context"
	"errors"
	"sync"
	"time"

	"easy_proxies/internal/config"
)

// Bounded local counters only: no identifiers, addresses, errors or credentials.
type localReachability struct {
	Total          int `json:"total"`
	Available      int `json:"effective_available"`
	FirstHop       int `json:"first_hop_timeout"`
	Tier1          int `json:"dial_tier_1"`
	Tier2          int `json:"dial_tier_2"`
	Tier3          int `json:"dial_tier_3"`
	Deferred       int `json:"dial_deferred_since_probe"`
	Auth           int `json:"http_auth_failed"`
	AuthPreviousOK int `json:"http_auth_previously_healthy"`
}

func (r *localReachability) add(s Snapshot) {
	r.Total++
	if s.EffectiveAvailable {
		r.Available++
	}
	if s.UpstreamAuthFailed && (s.ProtocolFamily == "http" || s.ProtocolFamily == "https") {
		r.Auth++
		if !s.LastProbeSuccessAt.IsZero() {
			r.AuthPreviousOK++
		}
	}
	if s.fixedDialStreak > 0 {
		r.FirstHop++
	}
	switch s.fixedDialStreak {
	case 2:
		r.Tier1++
	case 3:
		r.Tier2++
	case 4:
		r.Tier3++
	}
	if s.dialDeferred {
		r.Deferred++
	}
}

func (e *entry) currentDialEvidenceLocked() bool {
	return e.owner != nil && e.timeoutEpoch == e.owner.probeEpoch.Load() && e.fixedDialGen == e.reloadGen
}

func (e *entry) resetTimeoutsLocked() {
	e.probeTimeouts = 0
	e.fixedDialStreak = 0
	e.dialDeferred = false
}

// Called only for accepted probe results, before replacing lastProbeAt. The
// registry reuses an entry across reloads only for the same tag and exact URI.
// Never seed a streak from stored text or skip the new generation's own probe.
func (e *entry) observeTimeoutLocked(epoch uint64, now time.Time, err error) {
	if !errors.Is(err, context.DeadlineExceeded) || errors.Is(err, errMixedProbe) ||
		errors.Is(err, context.Canceled) || errors.Is(err, ErrUpstreamAuthenticationRequired) {
		e.resetTimeoutsLocked()
		return
	}
	e.dialDeferred = false
	if e.timeoutEpoch != epoch {
		e.probeTimeouts = 0
		if e.fixedDialGen == e.reloadGen {
			e.fixedDialStreak = 0
		}
	}
	e.timeoutEpoch = epoch
	e.probeTimeouts++
	if !errors.Is(err, ErrRepeatedUpstreamDialTimeout) || !config.IsManagedRuntimeNode(e.info.SourceKind, e.info.SourceRef) {
		e.fixedDialStreak = 0
		return
	}
	if now.Before(e.lastProbeAt) || now.Sub(e.lastProbeAt) > 24*time.Hour {
		e.fixedDialStreak = 0
	}
	e.fixedDialGen = e.reloadGen
	e.fixedDialStreak = min(4, e.fixedDialStreak+1)
}

func (e *entry) deferTimeoutProbe(epoch uint64, interval time.Duration, now time.Time, families *sync.Map) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	if interval <= 0 || interval > 3*time.Hour || e.timeoutEpoch != epoch || !e.initialCheckDone ||
		e.healthGen != e.reloadGen || e.available || e.upstreamAuthFailed || e.blacklist ||
		e.active.Load() > 0 || e.trafficProvenUsableLocked(now) || now.Before(e.lastProbeAt) {
		return false
	}
	switch e.info.ProtocolFamily {
	case "ss", "vmess", "vless":
	default:
		return false
	}
	if _, ok := families.Load(e.info.ProtocolFamily); !ok {
		return false
	}
	// A proven first hop gets 1/2/3 skipped ticks after 2/3/4 failed rounds.
	// Other timeouts keep their original single-tick policy. Half an interval
	// of slack accounts for probe queueing; skipping never advances the clock.
	ticks := 0
	if e.fixedDialGen == e.reloadGen && e.fixedDialStreak >= 2 {
		ticks = e.fixedDialStreak - 1
	} else if e.probeTimeouts >= 3 {
		ticks = 1
	}
	if ticks == 0 || now.Sub(e.lastProbeAt) >= time.Duration(ticks)*interval+interval/2 {
		return false
	}
	e.dialDeferred = e.fixedDialStreak >= 2
	return true
}
