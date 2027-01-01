package monitor

import (
	"context"
	"errors"
	"time"
)

func (m *Manager) StartPeriodicHealthCheck(interval, timeout time.Duration) {
	if interval <= 0 {
		interval = 2 * time.Hour
	}
	if timeout <= 0 {
		timeout = 10 * time.Second
	}

	m.healthMu.Lock()
	if m.healthIntervalC == nil {
		m.healthIntervalC = make(chan time.Duration, 1)
	}
	alreadyStarted := m.healthStarted
	m.healthInterval = interval
	m.healthTimeout = timeout
	intervalC := m.healthIntervalC
	if alreadyStarted {
		m.healthMu.Unlock()
		select {
		case intervalC <- interval:
		default:
		}
		m.mu.RLock()
		probeReady := m.probeReady
		m.mu.RUnlock()
		if probeReady {
			m.RequestProbeAllOnce(timeout)
		}
		return
	}
	if m.healthTicker != nil {
		m.healthTicker.Stop()
	}
	m.healthTicker = time.NewTicker(interval)
	ticker := m.healthTicker
	m.healthStarted = true
	m.healthMu.Unlock()

	m.mu.RLock()
	probeReady := m.probeReady
	m.mu.RUnlock()

	// 启动阶段先同步完成首轮 probe，避免 compat checkout 或 available-only
	// 视图在 effective 节点尚未建立时抢先拿到空结果。
	if probeReady {
		m.probeAllNodes(timeout)
	} else if m.logger != nil {
		m.logger.Warn("probe target not configured, periodic health check is waiting")
	}

	recoveryTicker := time.NewTicker(BlacklistRecoveryProbeInterval)
	go func() {
		defer recoveryTicker.Stop()
		currentInterval := interval
		for {
			select {
			case <-m.ctx.Done():
				return
			case newInterval := <-intervalC:
				if newInterval <= 0 {
					newInterval = 2 * time.Hour
				}
				// 重置 ticker
				currentInterval = newInterval
				m.healthMu.Lock()
				m.healthInterval = newInterval
				if m.healthTicker != nil {
					m.healthTicker.Stop()
				}
				m.healthTicker = time.NewTicker(newInterval)
				ticker = m.healthTicker
				m.healthMu.Unlock()
				if m.logger != nil {
					m.logger.Info("periodic health check interval updated: ", newInterval)
				}
			case <-ticker.C:
				m.startScheduledProbe(timeout, generationProbeOptions{periodicInterval: currentInterval})
			case <-recoveryTicker.C:
				m.startScheduledProbe(timeout, generationProbeOptions{recoveryOnly: true})
			}
		}
	}()

	if m.logger != nil {
		m.logger.Info("periodic health check started, interval: ", interval)
	}
}

// SetHealthCheckInterval updates the periodic health check interval at runtime.
// It is safe to call before StartPeriodicHealthCheck; it will be applied on start.
func (m *Manager) SetHealthCheckInterval(d time.Duration) {
	if d <= 0 {
		return
	}
	m.healthMu.Lock()
	m.healthInterval = d
	intervalC := m.healthIntervalC
	m.healthMu.Unlock()

	if intervalC != nil {
		select {
		case intervalC <- d:
		default:
			// drop if a newer update is already queued
		}
	}
}

// RequestProbeAllOnce triggers a full periodic probe round. Requests for the
// same generation and probe topology are de-duplicated; a newer generation or
// probe replacement supersedes and drains the older coordinator first.
func (m *Manager) RequestProbeAllOnce(timeout time.Duration) {
	if m.startBackgroundProbe(timeout) {
		m.resetPeriodicHealthTicker()
	}
}

func (m *Manager) startBackgroundProbe(timeout time.Duration) bool {
	return m.startScheduledProbe(timeout, generationProbeOptions{})
}

func (m *Manager) startScheduledProbe(timeout time.Duration, options generationProbeOptions) bool {
	m.probeRoundMu.Lock()
	defer m.probeRoundMu.Unlock()
	if exclusive := m.exclusive; exclusive != nil {
		select {
		case <-exclusive.done:
			m.exclusive = nil
			m.clearActiveRoundLocked(exclusive)
		default:
			// A synchronous generation probe owns the scheduler. The caller will
			// run its own fresh round, so a periodic tick must not compete with it.
			return false
		}
	}

	m.mu.RLock()
	ready := m.probeReady
	generation := m.reloadGen
	m.mu.RUnlock()
	if !ready {
		return false
	}
	probeEpoch := m.probeEpoch.Load()

	if active := m.probeRound; active != nil {
		select {
		case <-active.done:
			m.probeRound = nil
			m.clearActiveRoundLocked(active)
		default:
			if active.generation == generation && active.probeEpoch == probeEpoch &&
				(!active.recoveryOnly || options.recoveryOnly) {
				return false
			}
			m.invalidateActiveRoundLocked(active)
			active.cancel()
			<-active.done
			if m.probeRound == active {
				m.probeRound = nil
			}
		}
	}

	parent := m.ctx
	if parent == nil {
		parent = context.Background()
	}
	roundCtx, cancel := context.WithCancel(parent)
	round := &periodicProbeRound{
		id:                     m.nextRoundID.Add(1),
		generation:             generation,
		probeEpoch:             probeEpoch,
		probeSeq:               m.nextProbeSeq.Add(1),
		gateRev:                m.currentInitialProbeRev(),
		cancel:                 cancel,
		done:                   make(chan struct{}),
		generationProbeOptions: options,
	}
	m.setActiveRoundLocked(round)
	m.probeRound = round
	go m.runPeriodicProbeRound(roundCtx, round, timeout)
	return true
}

// probeAllNodes checks all registered nodes concurrently.
func (m *Manager) probeAllNodes(timeout time.Duration) {
	m.mu.RLock()
	generation := m.reloadGen
	m.mu.RUnlock()
	summary, err := m.ProbeGeneration(m.ctx, generation, timeout)
	m.reportProbeRound(summary, err, false)
}

func (m *Manager) runPeriodicProbeRound(
	ctx context.Context,
	round *periodicProbeRound,
	timeout time.Duration,
) {
	defer func() {
		round.cancel()
		close(round.done)
		m.probeRoundMu.Lock()
		if m.probeRound == round {
			m.probeRound = nil
		}
		m.clearActiveRoundLocked(round)
		m.probeRoundMu.Unlock()
	}()
	m.probeAllNodesForGeneration(
		ctx,
		round.generation,
		round.id,
		round.probeEpoch,
		round.probeSeq,
		round.gateRev,
		timeout,
		round.generationProbeOptions,
	)
}

func (m *Manager) setActiveRoundLocked(round *periodicProbeRound) {
	if round == nil {
		return
	}
	m.mu.Lock()
	m.activeRound = round.id
	m.mu.Unlock()
}

func (m *Manager) invalidateActiveRoundLocked(round *periodicProbeRound) {
	if round == nil {
		return
	}
	m.mu.Lock()
	if m.activeRound == round.id {
		m.activeRound = 0
	}
	m.mu.Unlock()
}

func (m *Manager) clearActiveRoundLocked(round *periodicProbeRound) {
	m.invalidateActiveRoundLocked(round)
}

func (m *Manager) resetPeriodicHealthTicker() {
	m.healthMu.Lock()
	if m.healthTicker != nil && m.healthInterval > 0 {
		m.healthTicker.Reset(m.healthInterval)
	}
	m.healthMu.Unlock()
}

func (m *Manager) upstreamAuthProbeCooldown() time.Duration {
	m.mu.RLock()
	cooldown := m.cfg.UpstreamAuthProbeCooldown
	m.mu.RUnlock()
	if cooldown <= 0 {
		return defaultUpstreamAuthProbeCooldown
	}
	return cooldown
}

func shouldSkipAuthFailedBackgroundProbe(e *entry, generation Generation, now time.Time, cooldown time.Duration) bool {
	if e == nil || cooldown <= 0 {
		return false
	}
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.initialCheckDone && e.reloadGen == generation && e.authProbeGen == generation &&
		e.upstreamAuthFailed && !e.authProbeAt.IsZero() && now.Before(e.authProbeAt.Add(cooldown))
}

func (m *Manager) probeAllNodesForGeneration(
	ctx context.Context,
	generation Generation,
	roundID uint64,
	probeEpoch uint64,
	probeSeq uint64,
	gateRev uint64,
	timeout time.Duration,
	options generationProbeOptions,
) {
	options.background = true
	if options.periodicInterval > 0 {
		m.initialProbeMu.Lock()
		if !m.initialProbeDone || m.initialProbeRev != gateRev {
			options.periodicInterval = 0
		}
		m.initialProbeMu.Unlock()
	}
	summary, err := m.probeGenerationWithOptions(ctx, generation, roundID, probeEpoch, probeSeq, timeout, options)
	// A bounded recovery subset is never proof that the full initial round ran.
	if !options.recoveryOnly {
		m.completeInitialProbeGateForRound(generation, roundID, probeEpoch, gateRev, err)
	}
	m.reportProbeRound(summary, err, options.recoveryOnly)
}

func (m *Manager) reportProbeRound(summary ProbeSummary, err error, recoveryOnly bool) {
	if m.logger == nil || errors.Is(err, ErrStaleGeneration) || errors.Is(err, context.Canceled) {
		return
	}
	if err != nil {
		m.logger.Warn("health check failed: ", err)
		return
	}
	// A replaced probe can discard in-flight results without changing the
	// generation. Don't announce completion of an incomplete round.
	if summary.Completed+summary.Skipped != summary.Total || (recoveryOnly && summary.Total == 0) {
		return
	}
	if recoveryOnly {
		m.logger.Info("recovery health retest completed: ", summary.Available, " healthy probes, ", summary.Failed, " failed, ", summary.Skipped, " skipped")
	} else {
		m.logger.Info("health check completed: ", summary.Available, " available, ", summary.Failed, " failed, ", summary.Skipped, " skipped")
	}
}
