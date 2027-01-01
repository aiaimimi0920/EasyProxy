package monitor

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type summarySourceSync SourceSyncStatus

func (s summarySourceSync) SourceSyncStatus() SourceSyncStatus { return SourceSyncStatus(s) }

func TestDebugSummaryAuthenticatedBoundedAndAnonymous(t *testing.T) {
	mgr, err := NewManager(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer mgr.Stop()
	srv := NewServer(Config{Password: "private-api-password"}, mgr, nil)
	defer close(srv.done)
	request := func(method string, authenticated bool, status int) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(method, "/api/debug/summary", nil)
		if authenticated {
			req.Header.Set("Authorization", "Bearer private-api-password")
		}
		rec := httptest.NewRecorder()
		srv.handler.ServeHTTP(rec, req)
		if rec.Code != status || (status != http.StatusOK && strings.Contains(rec.Body.String(), "node_health")) {
			t.Fatalf("unexpected response status=%d, want %d", rec.Code, status)
		}
		return rec
	}
	request(http.MethodGet, false, http.StatusUnauthorized)
	request(http.MethodPost, true, http.StatusMethodNotAllowed)
	empty := request(http.MethodGet, true, http.StatusOK)
	if strings.Contains(empty.Body.String(), "source_sync") || !strings.Contains(empty.Body.String(), `"tuic"`) {
		t.Fatal("missing reporter or empty native protocols misrepresented")
	}
	srv.SetSourceSyncReporter(summarySourceSync{
		Enabled: true, ManifestURL: "https://private-feed.invalid/token", LastError: "private-error",
		ConnectorWarning: "private-warning", FallbackActive: true,
		LastManifestFetch: ManifestFetchStats{Attempts: 3, ElapsedMs: 48000, FetchTimeouts: 1, BodyTimeouts: 2},
	})
	good := mgr.Register(NodeInfo{Tag: "private-good", ProtocolFamily: " HYSTERIA2 ", URI: "private-uri"})
	good.RecordSuccessWithLatency(time.Millisecond)
	bad := mgr.Register(NodeInfo{Tag: "private-bad", ProtocolFamily: "hysteria2"})
	bad.RecordSuccessWithLatency(time.Millisecond)
	bad.RecordFailure(ErrUpstreamAuthenticationRequired, "private-target.invalid:443")
	bad.RecordFailure(errors.New("private-later-failure"), "private-target.invalid:443")
	blacklisted := mgr.Register(NodeInfo{Tag: "private-blacklisted", ProtocolFamily: "tuic"})
	blacklisted.RecordSuccessWithLatency(time.Millisecond)
	blacklisted.Blacklist(time.Now().Add(time.Hour))
	for i := 0; i < 626; i++ {
		name := fmt.Sprintf("private-%d", i)
		mgr.Register(NodeInfo{Tag: name, ProtocolFamily: name, SourceRef: name})
		mgr.ObserveConnectionFailure("pool_select_udp_"+name, name, "private.invalid:443", errors.New(name), false)
	}
	for i := 0; i < 4; i++ {
		mgr.ObserveConnectionFailure("pool_select_udp_protocol", "private-good", "private.invalid:443", errors.New("no healthy UDP proxy"), true)
	}
	mgr.RecordConnectionCanceled("private-source")
	mgr.RecordConnectionRetry()
	rec := request(http.MethodGet, true, http.StatusOK)
	for _, blocked := range []string{"private-", "private.invalid", "top_targets", "top_members", "timeline", "last_error", "manifest_url", "connector_warning"} {
		if strings.Contains(rec.Body.String(), blocked) {
			t.Fatalf("summary exposed %q", blocked)
		}
	}
	if rec.Header().Get("Cache-Control") != "no-store" || rec.Body.Len() > 2048 {
		t.Fatalf("summary is cacheable or unexpectedly large (%d bytes)", rec.Body.Len())
	}
	var got debugSummary
	if err := json.Unmarshal(rec.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	h := got.NodeHealth
	if h.Total != 629 || h.EffectiveAvailable != 1 || h.Pending != 626 || h.Blacklisted != 1 || h.UpstreamAuthFailed != 1 ||
		h.ByProtocol["hysteria2"].Total != 2 || h.ByProtocol["hysteria2"].EffectiveAvailable != 1 ||
		h.ByProtocol["hysteria2"].UnavailableByCause[ConnErrorUpstreamAuth] != 1 || h.ByProtocol["tuic"].UnavailableByCause["blacklisted"] != 1 ||
		h.ByProtocol["other"].UnavailableByCause["pending"] != 626 {
		t.Fatalf("health: %+v", h)
	}
	d := got.ConnectionDiagnostics
	if d.ByCategory[ConnErrorNoHealthyProxy] != 4 || d.BySource["pool_select_udp_protocol"] != 4 || d.BySource["other"] != 626 ||
		d.TotalFailures != 630 || d.CancelledBySource["other"] != 1 || d.CancelledIgnored != 1 || d.RetryAttempts != 1 || d.SuppressedLogs != 3 {
		t.Fatalf("diagnostics: %+v", d)
	}
	if got.SourceSync == nil || !got.SourceSync.FallbackActive || got.SourceSync.LastManifestFetch.BodyTimeouts != 2 {
		t.Fatalf("source sync: %+v", got.SourceSync)
	}
}
