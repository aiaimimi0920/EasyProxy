package subscription

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"
	"testing"
	"testing/iotest"
	"time"

	"easy_proxies/internal/config"
)

type manifestTimeoutError struct{}

func (manifestTimeoutError) Error() string   { return "TLS handshake timeout" }
func (manifestTimeoutError) Timeout() bool   { return true }
func (manifestTimeoutError) Temporary() bool { return true }

func TestManifestTimeoutRetry(t *testing.T) {
	for _, tc := range []struct {
		name      string
		failures  int
		status    int
		body      string
		budget    time.Duration
		wantCalls int
		wantError bool
	}{
		{"recovers after two timeouts", 2, 200, `{"success":true,"sources":[]}`, 5 * time.Second, 3, false},
		{"bounded attempts", 9, 200, "", 5 * time.Second, 3, true},
		{"authentication is not retried", 0, 401, "", 5 * time.Second, 1, true},
		{"invalid JSON is not retried", 0, 200, "invalid", 5 * time.Second, 1, true},
		{"remote failure is not retried", 0, 200, `{"success":false}`, 5 * time.Second, 1, true},
		{"total budget includes backoff", 9, 200, "", 50 * time.Millisecond, 1, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			cfg := &config.Config{}
			cfg.SourceSync.ManifestURL = "https://manifest.invalid/sources"
			cfg.SourceSync.RequestTimeout = tc.budget
			calls := 0
			var requestCtx context.Context
			m := &Manager{ctx: context.Background(), logger: defaultLogger{}, httpClient: &http.Client{
				Transport: connectorRoundTripFunc(func(req *http.Request) (*http.Response, error) {
					calls++
					if requestCtx != nil && requestCtx != req.Context() {
						t.Fatal("retry reset request budget")
					}
					requestCtx = req.Context()
					if calls <= tc.failures {
						return nil, manifestTimeoutError{}
					}
					return &http.Response{StatusCode: tc.status, Body: io.NopCloser(strings.NewReader(tc.body)), Header: make(http.Header)}, nil
				}),
			}}
			_, stats, err := m.fetchManifestSources(cfg)
			if stats.Attempts != calls || stats.FetchTimeouts != min(calls, tc.failures) || stats.BodyTimeouts != 0 {
				t.Fatalf("unexpected fetch stats: %+v", stats)
			}
			if (err != nil) != tc.wantError || calls != tc.wantCalls {
				t.Fatalf("calls=%d error=%v", calls, err)
			}
		})
	}
}

func TestManifestStalledBodyHasRecoveryWindow(t *testing.T) {
	cfg := &config.Config{}
	cfg.SourceSync.ManifestURL = "https://manifest.invalid/sources"
	cfg.SourceSync.RequestTimeout = time.Minute
	var first context.Context
	calls := 0
	start := time.Now()
	m := &Manager{ctx: context.Background(), logger: defaultLogger{}, httpClient: &http.Client{
		Transport: connectorRoundTripFunc(func(req *http.Request) (*http.Response, error) {
			calls++
			deadline, ok := req.Context().Deadline()
			if !ok || deadline.After(start.Add(time.Minute+time.Second)) {
				t.Fatal("request escaped the total timeout")
			}
			var body io.Reader
			if calls == 1 {
				first = req.Context()
				body = io.MultiReader(strings.NewReader(`{"success":`), iotest.ErrReader(context.DeadlineExceeded))
			} else {
				initialDeadline, _ := first.Deadline()
				if first.Err() == nil || deadline.Sub(initialDeadline) < 14*time.Second {
					t.Fatalf("no recovery window: first=%v retry=%v", initialDeadline, deadline)
				}
				body = strings.NewReader(`{"success":true,"sources":[]}`)
			}
			return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(body)}, nil
		}),
	}}
	if _, _, err := m.fetchManifestSources(cfg); err != nil || calls != 2 {
		t.Fatalf("calls=%d err=%v", calls, err)
	}
}

func TestManifestRetryCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	cfg := &config.Config{}
	cfg.SourceSync.ManifestURL = "https://manifest.invalid/sources"
	m := &Manager{ctx: ctx, logger: defaultLogger{}, httpClient: &http.Client{Transport: connectorRoundTripFunc(func(req *http.Request) (*http.Response, error) {
		cancel()
		return nil, context.Canceled
	})}}
	_, _, err := m.fetchManifestSources(cfg)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("expected cancellation, got %v", err)
	}
}

func TestManifestFailureRedactsLogAndStatusButPreservesStage(t *testing.T) {
	cfg := &config.Config{SourceSync: config.SourceSyncConfig{
		Enabled: true, ManifestURL: "https://manifest.invalid/private-path?key=private-query",
		ManifestToken: "private-token", RequestTimeout: 5 * time.Second,
	}}
	logger := &capturedConnectorLogger{}
	m := New(cfg, nil)
	defer m.Stop()
	m.logger = logger
	m.refreshReloader = &fakeRefreshReloader{}
	calls := 0
	m.httpClient.Transport = connectorRoundTripFunc(func(req *http.Request) (*http.Response, error) {
		calls++
		if calls == 1 {
			return nil, manifestTimeoutError{}
		}
		return nil, errors.New("private-transport-detail")
	})
	m.doRefresh()
	logs := strings.Join(logger.lines, "\n")
	if calls != 2 || !strings.Contains(logs, "retrying (1/2) after ") || !strings.Contains(logs, "fetch manifest: network timeout") {
		t.Fatalf("missing retry stage or unexpected attempt count: %d, %s", calls, logs)
	}
	for _, text := range []string{logs, m.Status().LastError, m.SourceSyncStatus().LastError} {
		if strings.Contains(text, "private-") || strings.Contains(text, "manifest.invalid") || !strings.Contains(text, "fetch manifest: request failed") {
			t.Fatalf("unsafe or missing manifest error: %q", text)
		}
	}
}

func TestManifestBodyAndRequestErrorsNeverRenderInput(t *testing.T) {
	cfg := &config.Config{}
	m := &Manager{ctx: context.Background(), logger: defaultLogger{}, httpClient: &http.Client{
		Transport: connectorRoundTripFunc(func(*http.Request) (*http.Response, error) {
			return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(iotest.ErrReader(errors.New("private-body-detail")))}, nil
		}),
	}}
	for raw, stage := range map[string]string{
		"https://manifest.invalid/private-%zz": "create manifest request",
		"https://manifest.invalid/private-ok":  "decode manifest",
	} {
		cfg.SourceSync.ManifestURL = raw
		_, _, err := m.fetchManifestSources(cfg)
		if err == nil || !strings.HasPrefix(err.Error(), stage+": ") || strings.Contains(err.Error(), "private-") {
			t.Fatalf("unexpected %s error: %v", stage, err)
		}
	}
}
