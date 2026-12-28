package monitor

import (
	"net/http"
	"strings"
	"time"
)

// Keep the default debug view independent of the detailed node dump. Neither
// node identities, raw errors, target rankings nor arbitrary labels belong here.
type debugSummary struct {
	NodeHealth            debugNodeHealth               `json:"node_health"`
	ConnectionDiagnostics ConnectionDiagnosticsSnapshot `json:"connection_diagnostics"`
	SourceSync            *debugSourceSync              `json:"source_sync,omitempty"`
}

type debugSourceSync struct {
	Enabled           bool               `json:"enabled"`
	ManifestHealthy   bool               `json:"manifest_healthy"`
	LastSync          time.Time          `json:"last_sync"`
	LastSuccess       time.Time          `json:"last_success"`
	FallbackActive    bool               `json:"fallback_active"`
	LastManifestFetch ManifestFetchStats `json:"last_manifest_fetch"`
}

type debugProtocolHealth struct {
	Total              int `json:"total"`
	EffectiveAvailable int `json:"effective_available"`
}

type debugNodeHealth struct {
	Total              int                            `json:"total"`
	EffectiveAvailable int                            `json:"effective_available"`
	Pending            int                            `json:"pending"`
	Blacklisted        int                            `json:"blacklisted"`
	UpstreamAuthFailed int                            `json:"upstream_auth_failed"`
	ByProtocol         map[string]debugProtocolHealth `json:"by_protocol"`
}

func (s *Server) handleDebugSummary(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	if r.Method != http.MethodGet {
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	result := debugSummary{
		NodeHealth:            s.mgr.debugNodeHealth(),
		ConnectionDiagnostics: s.mgr.connDiag.summary(),
	}
	if reporter := s.sourceSyncSnapshot(); reporter != nil {
		status := reporter.SourceSyncStatus()
		result.SourceSync = &debugSourceSync{
			Enabled: status.Enabled, ManifestHealthy: status.ManifestHealthy,
			LastSync: status.LastSync, LastSuccess: status.LastSuccess,
			FallbackActive: status.FallbackActive, LastManifestFetch: status.LastManifestFetch,
		}
	}
	writeJSON(w, result)
}

func (m *Manager) debugNodeHealth() debugNodeHealth {
	// Include empty native UDP families explicitly. These counts describe the
	// pool, not whether a particular profile or destination may use a node.
	counts := debugNodeHealth{ByProtocol: map[string]debugProtocolHealth{"hysteria2": {}, "tuic": {}}}
	for _, e := range m.entriesSnapshot() {
		snap := e.snapshotWithTimeline(false)
		family := strings.ToLower(strings.TrimSpace(snap.ProtocolFamily))
		switch family {
		case "hysteria2", "tuic", "ss", "vmess", "vless", "trojan", "anytls", "wireguard", "http", "https", "socks", "socks5":
		default:
			family = "other"
		}
		protocol := counts.ByProtocol[family]
		protocol.Total++
		counts.Total++
		if snap.EffectiveAvailable {
			protocol.EffectiveAvailable++
			counts.EffectiveAvailable++
		}
		counts.ByProtocol[family] = protocol
		if !snap.InitialCheckDone {
			counts.Pending++
		}
		if snap.Blacklisted {
			counts.Blacklisted++
		}
		if snap.UpstreamAuthFailed {
			counts.UpstreamAuthFailed++
		}
	}
	return counts
}

// Build counters directly, without copying or sorting target/member rankings.
func (d *connectionDiagnostics) summary() ConnectionDiagnosticsSnapshot {
	result := ConnectionDiagnosticsSnapshot{ByCategory: map[string]uint64{}, BySource: map[string]uint64{}}
	if d == nil {
		return result
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	result.TotalFailures, result.CancelledIgnored = d.totalFailures, d.cancelledIgnored
	result.RetryAttempts, result.SuppressedLogs = d.retryAttempts, d.suppressedLogs
	// Only ClassifyConnectionError writes category keys. Sources, however,
	// are supplied by callers and must be limited to known operational labels.
	for category, n := range d.byCategory {
		result.ByCategory[category] = n
	}
	for source, n := range d.bySource {
		result.BySource[debugSource(source)] += n
	}
	if len(d.cancelledBySource) > 0 {
		result.CancelledBySource = make(map[string]uint64)
		for source, n := range d.cancelledBySource {
			result.CancelledBySource[debugSource(source)] += n
		}
	}
	return result
}

func debugSource(source string) string {
	switch source {
	case "pool_dial", "pool_stream", "gateway_direct_dial", "gateway_direct_fallback_dial", "inbound_http", "inbound_socks", "inbound_mixed":
		return source
	}
	for _, prefix := range []string{"pool_select_tcp_", "pool_select_udp_"} {
		if gate, ok := strings.CutPrefix(source, prefix); ok {
			switch gate {
			case "empty", "tag", "fingerprint", "region", "auth", "blacklist", "network", "protocol", "health", "filter":
				return source
			}
		}
	}
	return "other"
}
