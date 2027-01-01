package monitor

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"
)

func TestDeadlineKeepsOnlyLastProbePhase(t *testing.T) {
	for _, mixed := range []bool{false, true} {
		_, err := runProbeWithTimeout(context.Background(), 80*time.Millisecond, func(ctx context.Context) (time.Duration, error) {
			child, cancel := context.WithCancel(ctx)
			defer cancel()
			_, progress := WithProbeProgress(child)
			progress.Mark(ProbeDial)
			if mixed {
				progress.Failed(errors.New("403 private-response"))
			}
			progress.Mark(ProbeTLS)
			<-child.Done()
			return 0, child.Err()
		})
		if !errors.Is(err, context.DeadlineExceeded) || errors.Is(err, errMixedProbe) != mixed ||
			!strings.Contains(err.Error(), "tls handshake:") || strings.Contains(err.Error(), "private") {
			t.Fatalf("deadline mixed=%t: %v", mixed, err)
		}
	}
}

func TestProbeCancellationDoesNotBecomeTimeout(t *testing.T) {
	parent, stop := context.WithCancel(context.Background())
	defer stop()
	_, err := runProbeWithTimeout(parent, time.Second, func(ctx context.Context) (time.Duration, error) {
		_, progress := WithProbeProgress(ctx)
		progress.Mark(ProbeDial)
		stop()
		return 0, ctx.Err()
	})
	if err != context.Canceled {
		t.Fatalf("unexpected cancellation: %v", err)
	}
}
