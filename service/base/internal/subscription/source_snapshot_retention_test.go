package subscription

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"easy_proxies/internal/config"
)

func TestFailedManifestRefreshKeepsPublishedConnector(t *testing.T) {
	var phase atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch phase.Load() {
		case 0:
			fmt.Fprint(w, `{"success":true,"sources":[{"id":"remote","kind":"connector","name":"Remote","input":"https://ech.example.invalid","enabled":true}]}`)
		case 1:
			fmt.Fprint(w, `{"success":true,`)
			w.(http.Flusher).Flush()
			<-r.Context().Done()
		default:
			fmt.Fprint(w, `{"success":true,"sources":[{"id":"replacement","kind":"proxy_uri","name":"Replacement","input":"socks5://192.0.2.10:1080","enabled":true}]}`)
		}
	}))
	defer server.Close()

	connector := &fakeConnectorRuntime{returned: []RuntimeSource{{
		ID: "remote", Kind: SourceKindProxyURI, Name: "Remote",
		Input: "socks5://127.0.0.1:30123", Origin: "manifest",
	}}}
	cfg := &config.Config{SourceSync: config.SourceSyncConfig{
		Enabled: true, ManifestURL: server.URL, RequestTimeout: 300 * time.Millisecond,
	}}
	m := New(cfg, nil, WithConnectorRuntime(connector))
	defer m.Stop()
	reloader := &fakeRefreshReloader{}
	m.refreshReloader = reloader

	m.doRefresh()
	nodes, begins, _, reloads := reloader.snapshot()
	healthy := m.SourceSyncStatus()
	if len(nodes) != 1 || begins != 1 || reloads != 1 || !healthy.ManifestHealthy ||
		healthy.ConnectorInstanceCount != 1 || len(connector.got) != 1 {
		t.Fatalf("initial nodes=%v begins=%d reloads=%d health=%+v sources=%v", nodes, begins, reloads, healthy, connector.got)
	}

	phase.Store(1)
	m.doRefresh()
	retained, begins, _, reloads := reloader.snapshot()
	degraded := m.SourceSyncStatus()
	if len(connector.got) != 1 || connector.got[0].ID != "remote" {
		t.Fatalf("failed refresh reconciled away the active connector: %v", connector.got)
	}
	if !reflect.DeepEqual(retained, nodes) || begins != 1 || reloads != 1 {
		t.Fatalf("failed refresh changed the published routes: nodes=%v begins=%d reloads=%d", retained, begins, reloads)
	}
	if degraded.ManifestHealthy || degraded.FallbackActive || degraded.LastSuccess != healthy.LastSuccess ||
		degraded.LastManifestFetch.Attempts != 1 || degraded.LastManifestFetch.BodyTimeouts != 1 ||
		degraded.ManifestSourceCount != 1 || degraded.ConnectorInstanceCount != 1 ||
		!strings.Contains(degraded.LastError, "context deadline exceeded") || m.Status().LastError == "" {
		t.Fatalf("failed refresh did not retain effective counts and report failure: %+v", degraded)
	}

	phase.Store(2)
	connector.returned = nil
	m.doRefresh()
	replaced, begins, _, reloads := reloader.snapshot()
	if len(replaced) != 1 || replaced[0].Name != "Replacement" || begins != 2 || reloads != 2 || len(connector.got) != 0 ||
		!m.SourceSyncStatus().ManifestHealthy || m.SourceSyncStatus().LastManifestFetch.BodyTimeouts != 0 || m.Status().LastError != "" {
		t.Fatalf("a successfully published replacement was not applied: nodes=%v begins=%d reloads=%d status=%+v", replaced, begins, reloads, m.SourceSyncStatus())
	}
}
