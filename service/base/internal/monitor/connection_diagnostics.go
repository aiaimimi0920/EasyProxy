package monitor

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	ConnErrorCanceled         = "canceled"
	ConnErrorLocalClosed      = "local_closed"
	ConnErrorIOTimeout        = "io_timeout"
	ConnErrorDeadlineExceeded = "deadline_exceeded"
	ConnErrorRefused          = "dial_refused"
	ConnErrorUnreachable      = "network_unreachable"
	ConnErrorRemoteCircuit    = "remote_circuit_open"
	ConnErrorReset            = "conn_reset"
	ConnErrorEOF              = "early_eof"
	ConnErrorUpstreamAuth     = "upstream_auth"
	ConnErrorHTTPForbidden    = "http_forbidden"
	ConnErrorHTTPGateway      = "http_gateway"
	ConnErrorTLSHandshake     = "tls_handshake"
	ConnErrorBadHandshake     = "bad_handshake"
	ConnErrorDNSLookup        = "dns_lookup"
	ConnErrorNoHealthyProxy   = "no_healthy_proxy"
	ConnErrorOther            = "other"

	defaultConnLogWindow      = 60 * time.Second
	defaultConnLogMaxKeys     = 256
	defaultConnLogBurstEvery  = 50
	defaultConnDiagMaxEntries = 256
	defaultConnDiagTopN       = 10
)

// ClassifyConnectionError maps a transport/dial error to a stable diagnostic category.
// Normal cancellation and local socket close are separated from real upstream/target faults.
func ClassifyConnectionError(err error) string {
	if err == nil {
		return ""
	}
	if errors.Is(err, ErrUpstreamAuthenticationRequired) {
		return ConnErrorUpstreamAuth
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return ConnErrorDeadlineExceeded
	}
	var netErr net.Error
	if errors.As(err, &netErr) && netErr.Timeout() {
		return ConnErrorIOTimeout
	}
	if errors.Is(err, syscall.ECONNREFUSED) {
		return ConnErrorRefused
	}
	if errors.Is(err, syscall.ENETUNREACH) || errors.Is(err, syscall.EHOSTUNREACH) {
		return ConnErrorUnreachable
	}
	if errors.Is(err, syscall.ECONNRESET) || errors.Is(err, syscall.EPIPE) {
		return ConnErrorReset
	}
	if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
		return ConnErrorEOF
	}
	if errors.Is(err, context.Canceled) {
		return ConnErrorCanceled
	}
	if errors.Is(err, net.ErrClosed) || errors.Is(err, os.ErrClosed) {
		return ConnErrorLocalClosed
	}
	lower := strings.ToLower(err.Error())
	switch {
	case strings.Contains(lower, "remote: circuit breaker open:"):
		return ConnErrorRemoteCircuit
	case strings.Contains(lower, "no route to host") || strings.Contains(lower, "network is unreachable"):
		return ConnErrorUnreachable
	case strings.Contains(lower, "i/o timeout"):
		return ConnErrorIOTimeout
	case strings.Contains(lower, "context deadline exceeded"):
		return ConnErrorDeadlineExceeded
	case strings.Contains(lower, "connection refused") || strings.Contains(lower, "actively refused"):
		return ConnErrorRefused
	case strings.Contains(lower, "connection reset") || strings.Contains(lower, "broken pipe") || strings.Contains(lower, "forcibly closed"):
		return ConnErrorReset
	case strings.Contains(lower, "no healthy proxy") || strings.Contains(lower, "no healthy udp proxy"):
		return ConnErrorNoHealthyProxy
	case strings.Contains(lower, "tls handshake"), strings.Contains(lower, "remote error: tls:"), strings.Contains(lower, "x509:"):
		return ConnErrorTLSHandshake
	case strings.Contains(lower, "bad handshake"):
		return ConnErrorBadHandshake
	case strings.Contains(lower, "no such host"), strings.Contains(lower, "server misbehaving"):
		return ConnErrorDNSLookup
	// sing CONNECT errors and flattened multi-target probe failures. These
	// are diagnostic labels only; only the typed 407 triggers quarantine.
	case hasHTTPFailureStatus(lower, "403"):
		return ConnErrorHTTPForbidden
	case hasHTTPFailureStatus(lower, "502"), hasHTTPFailureStatus(lower, "503"), hasHTTPFailureStatus(lower, "504"):
		return ConnErrorHTTPGateway
	default:
		return ConnErrorOther
	}
}

func hasHTTPFailureStatus(text, status string) bool {
	for _, prefix := range []string{"unexpected status: ", "unexpected connect status ", "unexpected http status "} {
		if _, tail, ok := strings.Cut(text, prefix+status); ok && (tail == "" || tail[0] == ' ') {
			return true
		}
	}
	return false
}

// IsNormalCancellation reports whether the caller's parent context was canceled
// (as opposed to an upstream dial timeout or deadline).
func IsNormalCancellation(parentCtx context.Context, err error) bool {
	return parentCtx != nil && parentCtx.Err() == context.Canceled && IsNormalLocalCloseOrCancel(err)
}

// IsNormalLocalCloseOrCancel reports errors caused by local cancellation or a
// locally closed socket, never remote EOF, reset, or timeout faults.
func IsNormalLocalCloseOrCancel(err error) bool {
	if err == nil {
		return false
	}
	// A joined transport failure must not be hidden by a cancellation sibling.
	if joined, ok := err.(interface{ Unwrap() []error }); ok {
		children := joined.Unwrap()
		for _, child := range children {
			if !IsNormalLocalCloseOrCancel(child) {
				return false
			}
		}
		return len(children) > 0
	}
	if child := errors.Unwrap(err); child != nil {
		return IsNormalLocalCloseOrCancel(child)
	}
	return errors.Is(err, context.Canceled) || errors.Is(err, net.ErrClosed) || errors.Is(err, os.ErrClosed)
}

// ConnLogKey uniquely groups repeated connection errors without storing credentials
// or high-cardinality client ephemeral ports.
type ConnLogKey struct {
	Source      string
	Category    string
	Member      string
	Destination string
}

// ConnLogDecision describes whether a log line should be emitted now and how many
// prior duplicates were coalesced into it.
type ConnLogDecision struct {
	Emit       bool
	Suppressed uint64
	Evicted    []ConnLogFlush
}

// ConnLogFlush summarizes suppressed duplicate errors when an entry is evicted or flushed.
type ConnLogFlush struct {
	Key        ConnLogKey
	Suppressed uint64
}

type connLogBucket struct {
	windowStart time.Time
	lastSeen    time.Time
	suppressed  uint64
}

// ConnLogAggregator bounds duplicate connection-error log output while always
// preserving the first occurrence, periodic burst checkpoints, and suppressed counts.
type ConnLogAggregator struct {
	mu         sync.Mutex
	window     time.Duration
	maxKeys    int
	burstEvery uint64
	nowFn      func() time.Time
	buckets    map[ConnLogKey]*connLogBucket
}

// NewConnLogAggregator creates a bounded duplicate-error log coalescer.
func NewConnLogAggregator(window time.Duration, maxKeys int, burstEvery uint64) *ConnLogAggregator {
	if window <= 0 {
		window = defaultConnLogWindow
	}
	if maxKeys <= 0 {
		maxKeys = defaultConnLogMaxKeys
	}
	if burstEvery == 0 {
		burstEvery = defaultConnLogBurstEvery
	}
	return &ConnLogAggregator{
		window:     window,
		maxKeys:    maxKeys,
		burstEvery: burstEvery,
		nowFn:      time.Now,
		buckets:    make(map[ConnLogKey]*connLogBucket),
	}
}

// Observe records one error occurrence and decides whether to emit immediately.
// First occurrence of any key in a window is always emitted immediately.
func (a *ConnLogAggregator) Observe(key ConnLogKey) ConnLogDecision {
	if a == nil {
		return ConnLogDecision{Emit: true}
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	key.Destination = SafeDiagnosticTarget(key.Destination)
	key.Member = SafeDiagnosticMember(key.Member)
	now := a.now()

	if bucket, ok := a.buckets[key]; ok {
		if now.Sub(bucket.windowStart) >= a.window {
			suppressed := bucket.suppressed
			bucket.windowStart = now
			bucket.lastSeen = now
			bucket.suppressed = 0
			return ConnLogDecision{Emit: true, Suppressed: suppressed}
		}
		bucket.lastSeen = now
		if bucket.suppressed+1 >= a.burstEvery {
			suppressed := bucket.suppressed
			bucket.suppressed = 0
			return ConnLogDecision{Emit: true, Suppressed: suppressed}
		}
		bucket.suppressed++
		return ConnLogDecision{Emit: false}
	}

	evicted := a.evictIfNeededLocked(now)
	a.buckets[key] = &connLogBucket{
		windowStart: now,
		lastSeen:    now,
	}
	return ConnLogDecision{Emit: true, Evicted: evicted}
}

// FormatSuppressedSuffix returns a human-readable suffix when duplicates were coalesced.
func FormatSuppressedSuffix(suppressed uint64) string {
	if suppressed == 0 {
		return ""
	}
	return fmt.Sprintf(" (suppressed %d similar errors)", suppressed)
}

func (a *ConnLogAggregator) now() time.Time {
	if a != nil && a.nowFn != nil {
		return a.nowFn()
	}
	return time.Now()
}

func (a *ConnLogAggregator) evictIfNeededLocked(now time.Time) []ConnLogFlush {
	if len(a.buckets) < a.maxKeys {
		return nil
	}
	var flushed []ConnLogFlush
	var oldestKey ConnLogKey
	var oldestTime time.Time
	hasOldest := false
	for k, b := range a.buckets {
		if now.Sub(b.windowStart) >= a.window {
			if b.suppressed > 0 {
				flushed = append(flushed, ConnLogFlush{Key: k, Suppressed: b.suppressed})
			}
			delete(a.buckets, k)
			continue
		}
		if !hasOldest || b.lastSeen.Before(oldestTime) {
			oldestKey = k
			oldestTime = b.lastSeen
			hasOldest = true
		}
	}
	if len(a.buckets) >= a.maxKeys && hasOldest {
		if b := a.buckets[oldestKey]; b != nil && b.suppressed > 0 {
			flushed = append(flushed, ConnLogFlush{Key: oldestKey, Suppressed: b.suppressed})
		}
		delete(a.buckets, oldestKey)
	}
	return flushed
}

// ConnDiagnosticEntry summarizes bounded failure counts for one destination or proxy member.
type ConnDiagnosticEntry struct {
	Key          string    `json:"key"`
	Count        uint64    `json:"count"`
	LastCategory string    `json:"last_category"`
	LastSeen     time.Time `json:"last_seen"`
}

// ConnectionDiagnosticsSnapshot is the bounded operational view exposed via /api/debug.
type ConnectionDiagnosticsSnapshot struct {
	TotalFailures     uint64                `json:"total_failures"`
	CancelledIgnored  uint64                `json:"cancelled_ignored"`
	RetryAttempts     uint64                `json:"retry_attempts"`
	SuppressedLogs    uint64                `json:"suppressed_logs"`
	ByCategory        map[string]uint64     `json:"by_category"`
	BySource          map[string]uint64     `json:"by_source"`
	CancelledBySource map[string]uint64     `json:"cancelled_by_source,omitempty"`
	TopTargets        []ConnDiagnosticEntry `json:"top_targets,omitempty"`
	TopMembers        []ConnDiagnosticEntry `json:"top_members,omitempty"`
}

type connDiagCounter struct {
	count        uint64
	lastCategory string
	lastSeen     time.Time
}

type connectionDiagnostics struct {
	mu                sync.Mutex
	totalFailures     uint64
	cancelledIgnored  uint64
	retryAttempts     uint64
	suppressedLogs    uint64
	byCategory        map[string]uint64
	bySource          map[string]uint64
	cancelledBySource map[string]uint64
	targets           map[string]*connDiagCounter
	members           map[string]*connDiagCounter
	aggregator        *ConnLogAggregator
	maxEntries        int
}

func newConnectionDiagnostics() *connectionDiagnostics {
	return &connectionDiagnostics{
		byCategory:        make(map[string]uint64),
		bySource:          make(map[string]uint64),
		cancelledBySource: make(map[string]uint64),
		targets:           make(map[string]*connDiagCounter),
		members:           make(map[string]*connDiagCounter),
		aggregator:        NewConnLogAggregator(defaultConnLogWindow, defaultConnLogMaxKeys, defaultConnLogBurstEvery),
		maxEntries:        defaultConnDiagMaxEntries,
	}
}

func SafeDiagnosticTarget(target string) string {
	cleaned := strings.ToLower(strings.TrimSpace(target))
	if cleaned == "" {
		return ""
	}
	if idx := strings.LastIndex(cleaned, "@"); idx >= 0 {
		cleaned = cleaned[idx+1:]
	}
	host, port, err := net.SplitHostPort(cleaned)
	if err != nil || len(host) == 0 || len(host) > 253 || len(port) == 0 || len(port) > 5 ||
		strings.Trim(port, "0123456789") != "" {
		return ""
	}
	if net.ParseIP(host) == nil && strings.Trim(host, "abcdefghijklmnopqrstuvwxyz0123456789.-") != "" {
		return ""
	}
	return net.JoinHostPort(host, port)
}

func SafeDiagnosticMember(member string) string {
	if len(member) > 128 || strings.Trim(strings.ToLower(member), "abcdefghijklmnopqrstuvwxyz0123456789._-") != "" {
		return ""
	}
	return member
}

func (d *connectionDiagnostics) observeFailure(source, member, destination string, err error, allowCoalesce bool) (string, ConnLogDecision) {
	category := ClassifyConnectionError(err)
	if category == "" {
		category = ConnErrorOther
	}
	destination = SafeDiagnosticTarget(destination)
	member = SafeDiagnosticMember(member)
	d.mu.Lock()
	defer d.mu.Unlock()
	now := d.aggregator.now()
	d.totalFailures++
	d.byCategory[category]++
	if source != "" {
		d.bySource[source]++
	}
	if destination != "" {
		d.incrementBoundedLocked(d.targets, destination, category, now)
	}
	if member != "" {
		d.incrementBoundedLocked(d.members, member, category, now)
	}
	if !allowCoalesce {
		return category, ConnLogDecision{Emit: true}
	}
	key := ConnLogKey{
		Source:      source,
		Category:    category,
		Member:      member,
		Destination: destination,
	}
	decision := d.aggregator.Observe(key)
	if !decision.Emit {
		d.suppressedLogs++
	}
	return category, decision
}

func (d *connectionDiagnostics) recordCanceled(source string) {
	d.mu.Lock()
	d.cancelledIgnored++
	if source != "" {
		d.cancelledBySource[source]++
	}
	d.mu.Unlock()
}

func (d *connectionDiagnostics) recordRetry() {
	d.mu.Lock()
	d.retryAttempts++
	d.mu.Unlock()
}

func (d *connectionDiagnostics) incrementBoundedLocked(m map[string]*connDiagCounter, key, category string, now time.Time) {
	if entry, ok := m[key]; ok {
		entry.count++
		entry.lastCategory = category
		entry.lastSeen = now
		return
	}
	if len(m) >= d.maxEntries {
		var oldestKey string
		var oldestTime time.Time
		for k, v := range m {
			if oldestKey == "" || v.lastSeen.Before(oldestTime) {
				oldestKey = k
				oldestTime = v.lastSeen
			}
		}
		if oldestKey != "" {
			delete(m, oldestKey)
		}
	}
	m[key] = &connDiagCounter{count: 1, lastCategory: category, lastSeen: now}
}

func (d *connectionDiagnostics) snapshot() ConnectionDiagnosticsSnapshot {
	d.mu.Lock()
	defer d.mu.Unlock()

	byCategory := make(map[string]uint64, len(d.byCategory))
	for k, v := range d.byCategory {
		byCategory[k] = v
	}
	bySource := make(map[string]uint64, len(d.bySource))
	for k, v := range d.bySource {
		bySource[k] = v
	}
	var cancelledBySource map[string]uint64
	if len(d.cancelledBySource) > 0 {
		cancelledBySource = make(map[string]uint64, len(d.cancelledBySource))
		for k, v := range d.cancelledBySource {
			cancelledBySource[k] = v
		}
	}
	return ConnectionDiagnosticsSnapshot{
		TotalFailures:     d.totalFailures,
		CancelledIgnored:  d.cancelledIgnored,
		RetryAttempts:     d.retryAttempts,
		SuppressedLogs:    d.suppressedLogs,
		ByCategory:        byCategory,
		BySource:          bySource,
		CancelledBySource: cancelledBySource,
		TopTargets:        topDiagnosticEntries(d.targets, defaultConnDiagTopN),
		TopMembers:        topDiagnosticEntries(d.members, defaultConnDiagTopN),
	}
}

func topDiagnosticEntries(m map[string]*connDiagCounter, limit int) []ConnDiagnosticEntry {
	if len(m) == 0 || limit <= 0 {
		return nil
	}
	entries := make([]ConnDiagnosticEntry, 0, len(m))
	for k, v := range m {
		entries = append(entries, ConnDiagnosticEntry{
			Key:          k,
			Count:        v.count,
			LastCategory: v.lastCategory,
			LastSeen:     v.lastSeen,
		})
	}
	sort.Slice(entries, func(i, j int) bool {
		if entries[i].Count != entries[j].Count {
			return entries[i].Count > entries[j].Count
		}
		if !entries[i].LastSeen.Equal(entries[j].LastSeen) {
			return entries[i].LastSeen.After(entries[j].LastSeen)
		}
		return entries[i].Key < entries[j].Key
	})
	if len(entries) > limit {
		entries = entries[:limit]
	}
	return entries
}

// ObserveConnectionFailure records a real connection fault for diagnostics and,
// when allowCoalesce is true, applies bounded duplicate-log sampling.
func (m *Manager) ObserveConnectionFailure(source, member, destination string, err error, allowCoalesce bool) (string, ConnLogDecision) {
	if m == nil || m.connDiag == nil {
		return ClassifyConnectionError(err), ConnLogDecision{Emit: true}
	}
	return m.connDiag.observeFailure(source, member, destination, err, allowCoalesce)
}

// RecordConnectionCanceled increments the normal-cancellation diagnostic counter.
func (m *Manager) RecordConnectionCanceled(source string) {
	if m == nil || m.connDiag == nil {
		return
	}
	m.connDiag.recordCanceled(source)
}

// RecordConnectionRetry increments the pool retry diagnostic counter.
func (m *Manager) RecordConnectionRetry() {
	if m == nil || m.connDiag == nil {
		return
	}
	m.connDiag.recordRetry()
}

// ConnectionDiagnostics returns a bounded snapshot of connection failure and
// cancellation diagnostics for /api/debug.
func (m *Manager) ConnectionDiagnostics() ConnectionDiagnosticsSnapshot {
	if m == nil || m.connDiag == nil {
		return ConnectionDiagnosticsSnapshot{
			ByCategory: map[string]uint64{},
			BySource:   map[string]uint64{},
		}
	}
	return m.connDiag.snapshot()
}
