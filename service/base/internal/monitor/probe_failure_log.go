package monitor

import "sync"

// One warning per bulk round; accepted per-node errors remain in the node's
// timeline and last_error. Skipped probes and cancelled rounds are not faults.
type probeFailureLog struct {
	logger Logger
	mu     sync.Mutex
	counts map[string]int
}

func (l *probeFailureLog) record(err error) {
	if l.logger == nil {
		return
	}
	category := ClassifyConnectionError(err)
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.counts == nil {
		l.counts = make(map[string]int)
	}
	l.counts[category]++
}

// Called only after all of this round's probe workers have finished.
func (l *probeFailureLog) report(generation Generation) {
	if len(l.counts) != 0 {
		l.logger.Warn("probe failures: generation=", generation, " by_category=", l.counts)
	}
}
