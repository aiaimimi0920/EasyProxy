package monitor

import (
	"sort"
	"time"
)

// Bound each supplemental round to the existing automatic worker ceiling. This
// does not reset the full-probe timer or depend on an incoming business request.
const blacklistRecoveryProbeBatch = 16

func blacklistRecoveryProbeTasks(tasks []generationProbeTask, generation Generation, now time.Time) []generationProbeTask {
	due := tasks[:0]
	lastProbes := make(map[string]time.Time, len(tasks))
	for _, task := range tasks {
		e := task.entry
		e.mu.RLock()
		lastProbe := e.lastProbeAt
		eligible := e.reloadGen == generation && e.probe != nil && e.blacklist &&
			!e.upstreamAuthFailed && !e.until.IsZero() && now.Before(e.until) &&
			(lastProbe.IsZero() || !now.Before(lastProbe.Add(BlacklistRecoveryProbeInterval)))
		e.mu.RUnlock()
		if eligible {
			due = append(due, task)
			lastProbes[task.tag] = lastProbe
		}
	}
	// Oldest first avoids permanently favoring a small alphabetic/latency subset
	// when more than one batch is isolated. Ties have deterministic tag ordering.
	sort.Slice(due, func(i, j int) bool {
		left, right := lastProbes[due[i].tag], lastProbes[due[j].tag]
		if !left.Equal(right) {
			return left.Before(right)
		}
		return due[i].tag < due[j].tag
	})
	if len(due) > blacklistRecoveryProbeBatch {
		due = due[:blacklistRecoveryProbeBatch]
	}
	return due
}
