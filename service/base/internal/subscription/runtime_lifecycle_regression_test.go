package subscription

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"sync"
	"testing"
	"time"

	"easy_proxies/internal/config"
)

type completionBarrierContext struct {
	context.Context
	completed <-chan struct{}
}

func (c completionBarrierContext) Deadline() (time.Time, bool) {
	// Force the refresh to finish before WithTimeout returns to RefreshNow.
	select {
	case <-c.completed:
	case <-c.Context.Done():
	}
	return c.Context.Deadline()
}

func TestRefreshNowObservesCompletionBeforeWaitStarts(t *testing.T) {
	for _, refreshError := range []string{"", "synthetic fetch failure"} {
		t.Run(fmt.Sprintf("error=%q", refreshError), func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			completed := make(chan struct{})
			m := &Manager{
				baseCfg:       &config.Config{Subscriptions: []string{"https://example.invalid/sub"}},
				ctx:           completionBarrierContext{Context: ctx, completed: completed},
				manualRefresh: make(chan struct{}, 1),
				refreshDone:   make(chan struct{}),
			}
			go func() {
				select {
				case <-m.manualRefresh:
					m.mu.Lock()
					m.status.LastError = refreshError
					m.status.RefreshCount++
					close(m.refreshDone)
					m.refreshDone = make(chan struct{})
					m.mu.Unlock()
				case <-ctx.Done():
				}
				close(completed)
			}()
			err := m.RefreshNow()
			if refreshError == "" && err != nil {
				t.Fatalf("completed refresh returned %v", err)
			}
			if refreshError != "" && (err == nil || !strings.Contains(err.Error(), refreshError)) {
				t.Fatalf("completed refresh error = %v, want %q", err, refreshError)
			}
		})
	}
}

type capturedConnectorLogger struct {
	mu    sync.Mutex
	lines []string
}

func (l *capturedConnectorLogger) Infof(format string, args ...any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.lines = append(l.lines, fmt.Sprintf(format, args...))
}
func (l *capturedConnectorLogger) Warnf(format string, args ...any)  { l.Infof(format, args...) }
func (l *capturedConnectorLogger) Errorf(format string, args ...any) { l.Infof(format, args...) }

func TestConnectorLogsDrainChildOutputBeforeExit(t *testing.T) {
	const childEnv = "EASYPROXY_TEST_CONNECTOR_LOG_CHILD"
	if os.Getenv(childEnv) == "1" {
		_, _ = io.WriteString(os.Stdout, strings.Repeat("x", 256*1024)+"\nafter-long-line\nstdout-tail")
		_, _ = io.WriteString(os.Stderr, "stderr-tail")
		os.Exit(0)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestConnectorLogsDrainChildOutputBeforeExit$")
	cmd.Env = append(os.Environ(), childEnv+"=1")
	logger := &capturedConnectorLogger{}
	m := &connectorRuntimeManager{logger: logger}
	flush := m.attachConnectorLogs(cmd, "test")
	if err := cmd.Run(); err != nil {
		t.Fatal(err)
	}
	flush()
	output := strings.Join(logger.lines, "\n")
	for _, line := range []string{
		"[connector:test:stdout] after-long-line",
		"[connector:test:stdout] stdout-tail",
		"[connector:test:stderr] stderr-tail",
	} {
		if !strings.Contains(output, line) {
			t.Errorf("missing child output %q", line)
		}
	}
	if strings.Count(output, " [truncated]") != 1 || strings.Contains(output, "log read failed") || len(output) > 66*1024 {
		t.Fatal("oversized line was not reported with bounded output")
	}
}
