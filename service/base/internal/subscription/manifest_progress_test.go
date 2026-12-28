//go:build go1.25

package subscription

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"easy_proxies/internal/config"
)

type manifestReadFunc func([]byte) (int, error)

func (f manifestReadFunc) Read(p []byte) (int, error) { return f(p) }

func TestManifestBodyProgressBudget(t *testing.T) {
	for _, mode := range []string{"stalled-twice", "stalled-after-fetch-timeout", "always-stalled", "slow-progress", "cancel"} {
		t.Run(mode, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				ctx, cancel := context.WithCancel(context.Background())
				defer cancel()
				cfg := &config.Config{SourceSync: config.SourceSyncConfig{
					Enabled: true, ManifestURL: "https://manifest.invalid/", RequestTimeout: time.Minute,
				}}
				const valid = `{"success":true,"sources":[]}`
				calls := 0
				transport := connectorRoundTripFunc(func(req *http.Request) (*http.Response, error) {
					calls++
					var body io.Reader
					switch {
					case mode == "stalled-after-fetch-timeout" && calls == 1:
						time.Sleep(10 * time.Second)
						return nil, manifestTimeoutError{}
					case mode == "slow-progress":
						chunks := []string{`{"success":`, `true,`, `"sources":`, `[]}`}
						body = manifestReadFunc(func(p []byte) (int, error) {
							time.Sleep(10 * time.Second)
							n := copy(p, chunks[0])
							chunks = chunks[1:]
							return n, nil
						})
					case calls == 3 && mode != "always-stalled":
						body = strings.NewReader(valid)
					default:
						body = io.MultiReader(strings.NewReader(`{"success":`), manifestReadFunc(func([]byte) (int, error) {
							if mode == "cancel" {
								cancel()
							}
							<-req.Context().Done()
							return 0, req.Context().Err()
						}))
					}
					return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(body)}, nil
				})
				m := &Manager{ctx: ctx, logger: defaultLogger{}, httpClient: &http.Client{Transport: transport}}
				_, stats, err := m.fetchManifestSources(cfg)
				if stats.Attempts != calls {
					t.Fatalf("attempts=%d calls=%d", stats.Attempts, calls)
				}
				var ok bool
				switch mode {
				case "stalled-twice":
					ok = err == nil && calls == 3 && stats.BodyTimeouts == 2 && stats.ElapsedMs == 33000
				case "stalled-after-fetch-timeout":
					ok = err == nil && calls == 3 && stats.FetchTimeouts == 1 && stats.BodyTimeouts == 1 && stats.ElapsedMs == 28000
				case "always-stalled":
					ok = errors.Is(err, context.DeadlineExceeded) && calls == 3 && stats.BodyTimeouts == 3 && stats.ElapsedMs == 60000
				case "slow-progress":
					ok = err == nil && calls == 1 && stats.BodyTimeouts == 0 && stats.ElapsedMs == 40000
				case "cancel":
					ok = errors.Is(err, context.Canceled) && calls == 1 && stats.BodyTimeouts == 0 && stats.ElapsedMs == 0
				}
				if !ok {
					t.Fatalf("fetch=%+v err=%v", stats, err)
				}
			})
		})
	}
}
