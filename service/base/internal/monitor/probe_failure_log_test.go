package monitor

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"
)

type probeWarnRecorder struct {
	mu    sync.Mutex
	lines []string
}

func (*probeWarnRecorder) Info(...any) {}
func (l *probeWarnRecorder) Warn(args ...any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.lines = append(l.lines, fmt.Sprint(args...))
}

func TestBulkProbeWarnsOnceWithoutLosingNodeResults(t *testing.T) {
	for _, path := range []string{"generation", "quorum"} {
		t.Run(path, func(t *testing.T) {
			m, err := NewManager(Config{ProbeTarget: "tcp://127.0.0.1:1"})
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(m.Stop)
			var log probeWarnRecorder
			m.SetLogger(&log)
			var handles []*EntryHandle
			for i, cause := range []error{context.DeadlineExceeded, context.DeadlineExceeded, ErrUpstreamAuthenticationRequired} {
				h := m.Register(NodeInfo{Tag: fmt.Sprintf("private-node-%d", i)})
				h.SetProbe(func(context.Context) (time.Duration, error) {
					return 0, fmt.Errorf("private-probe-detail: %w", cause)
				})
				handles = append(handles, h)
			}
			var summary ProbeSummary
			if path == "generation" {
				summary, err = m.ProbeGeneration(context.Background(), 0, time.Second)
			} else {
				summary, err = m.ProbeGenerationAtLeast(context.Background(), 0, 1, time.Second)
			}
			if err != nil || summary.Failed != 3 || summary.Available != 0 {
				t.Fatalf("summary=%+v err=%v", summary, err)
			}
			for i, h := range handles {
				s := h.Snapshot()
				if s.FailureCount != 1 || s.Available || s.UpstreamAuthFailed != (i == 2) ||
					!strings.Contains(s.LastError, "private-probe-detail") {
					t.Fatalf("unexpected health state for node %d", i)
				}
			}
			if len(log.lines) != 1 || !strings.Contains(log.lines[0], "deadline_exceeded:2") ||
				!strings.Contains(log.lines[0], "upstream_auth:1") || strings.Contains(log.lines[0], "private-") {
				t.Fatalf("unexpected bulk probe warnings: %v", log.lines)
			}
		})
	}
}

func TestCancelledProbeDoesNotCountAsRoundFailure(t *testing.T) {
	m, err := NewManager(Config{ProbeTarget: "tcp://127.0.0.1:1"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(m.Stop)
	var log probeWarnRecorder
	m.SetLogger(&log)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	h := m.Register(NodeInfo{Tag: "cancelled"})
	h.SetProbe(func(context.Context) (time.Duration, error) {
		cancel()
		return 0, context.Canceled
	})
	_, err = m.ProbeGeneration(ctx, 0, time.Second)
	if !errors.Is(err, context.Canceled) || len(log.lines) != 0 || h.Snapshot().FailureCount != 0 {
		t.Fatalf("cancelled round: err=%v warnings=%v", err, log.lines)
	}
}
