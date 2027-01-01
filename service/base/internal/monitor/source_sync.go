package monitor

import "time"

// ManifestFetchStats describes the last completed fetch, including backoff.
// Keep this value free of request, response and error text.
type ManifestFetchStats struct {
	Attempts             int   `json:"attempts"`
	ElapsedMs            int64 `json:"elapsed_ms"`
	FetchTimeouts        int   `json:"fetch_timeouts"`
	BodyTimeouts         int   `json:"body_timeouts"`
	DialTimeouts         int   `json:"dial_timeouts,omitempty"`
	TLSHandshakeTimeouts int   `json:"tls_handshake_timeouts,omitempty"`
	HeaderTimeouts       int   `json:"header_timeouts,omitempty"`
}

// SourceSyncStatus reports the health and current activation state of runtime source sync.
type SourceSyncStatus struct {
	Enabled                bool               `json:"enabled"`
	ManifestURL            string             `json:"manifest_url"`
	ManifestHealthy        bool               `json:"manifest_healthy"`
	LastManifestFetch      ManifestFetchStats `json:"last_manifest_fetch"`
	LastSync               time.Time          `json:"last_sync"`
	LastSuccess            time.Time          `json:"last_success"`
	LastError              string             `json:"last_error,omitempty"`
	ConnectorWarning       string             `json:"connector_warning,omitempty"`
	FallbackActive         bool               `json:"fallback_active"`
	LocalSourceCount       int                `json:"local_source_count"`
	ManifestSourceCount    int                `json:"manifest_source_count"`
	FallbackSourceCount    int                `json:"fallback_source_count"`
	ConnectorSourceCount   int                `json:"connector_source_count"`
	ConnectorInstanceCount int                `json:"connector_instance_count"`
}
