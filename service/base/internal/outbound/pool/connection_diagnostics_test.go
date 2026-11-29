package pool

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/log"
	M "github.com/sagernet/sing/common/metadata"
	N "github.com/sagernet/sing/common/network"
)

func TestPoolLeavesConnectionLifecycleToRouter(t *testing.T) {
	out := any((*poolOutbound)(nil))
	if _, ok := out.(adapter.ConnectionHandlerEx); ok {
		t.Fatal("pool intercepted TCP lifecycle")
	}
	if _, ok := out.(adapter.PacketConnectionHandlerEx); ok {
		t.Fatal("pool intercepted UDP lifecycle")
	}
}

type capturePoolLogger struct {
	log.ContextLogger
	mu    sync.Mutex
	infos []string
	warns []string
	debug []string
}

func (l *capturePoolLogger) Info(args ...any) {
	l.mu.Lock()
	l.infos = append(l.infos, fmt.Sprint(args...))
	l.mu.Unlock()
}

func (l *capturePoolLogger) Warn(args ...any) {
	l.mu.Lock()
	l.warns = append(l.warns, fmt.Sprint(args...))
	l.mu.Unlock()
}

func (l *capturePoolLogger) Debug(args ...any) {
	l.mu.Lock()
	l.debug = append(l.debug, fmt.Sprint(args...))
	l.mu.Unlock()
}

type blockingDialOutbound struct {
	failingOutbound
	started chan struct{}
}

func (o *blockingDialOutbound) DialContext(ctx context.Context, _ string, _ M.Socksaddr) (net.Conn, error) {
	select {
	case o.started <- struct{}{}:
	default:
	}
	<-ctx.Done()
	return nil, ctx.Err()
}

type timeoutDialOutbound struct {
	failingOutbound
	err error
}

func (o *timeoutDialOutbound) DialContext(_ context.Context, _ string, _ M.Socksaddr) (net.Conn, error) {
	return nil, o.err
}

func TestPoolDialNormalCancellationDoesNotPenalizeOrLogFailure(t *testing.T) {
	ResetSharedStateStore()
	defer ResetSharedStateStore()

	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	entry := mgr.Register(monitor.NodeInfo{Tag: "node-cancel", Name: "Node Cancel"})
	entry.RecordSuccessWithLatency(20 * time.Millisecond)
	shared := acquireSharedState("node-cancel")
	shared.attachEntry(entry)

	blocker := &blockingDialOutbound{started: make(chan struct{}, 1)}
	logger := &capturePoolLogger{ContextLogger: log.NewNOPFactory().Logger()}
	p := &poolOutbound{
		mode:    modeAuto,
		logger:  logger,
		monitor: mgr,
		members: []*memberState{{tag: "node-cancel", outbound: blocker, entry: entry, shared: shared}},
		options: Options{
			Mode:              modeAuto,
			FailureThreshold:  1,
			BlacklistDuration: time.Hour,
			MaxRetries:        2,
		},
	}

	parentCtx, cancel := context.WithCancel(context.Background())
	go func() {
		<-blocker.started
		cancel()
	}()

	_, dialErr := p.DialContext(parentCtx, N.NetworkTCP, M.ParseSocksaddrHostPort("slow.example", 443))
	if !errors.Is(dialErr, context.Canceled) {
		t.Fatalf("DialContext() error = %v, want context.Canceled", dialErr)
	}
	if shared.isTransportBlacklisted(N.NetworkTCP, time.Now()) {
		t.Fatal("normal caller cancellation blacklisted a healthy proxy node")
	}
	if snap := entry.Snapshot(); snap.FailureCount != 0 {
		t.Fatalf("normal caller cancellation recorded failure count %d", snap.FailureCount)
	}
	if len(logger.warns) != 0 {
		t.Fatalf("normal caller cancellation emitted WARN logs: %v", logger.warns)
	}
	diag := mgr.ConnectionDiagnostics()
	if diag.CancelledIgnored != 1 || diag.TotalFailures != 0 {
		t.Fatalf("diagnostics should count normal cancellation without failure: %+v", diag)
	}
}

func TestPoolDialTimeoutCoalescesDuplicatesAndPreservesRealFailuresAndBlacklist(t *testing.T) {
	ResetSharedStateStore()
	defer ResetSharedStateStore()

	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	// Real synthetic local TCP i/o timeout error.
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	defer ln.Close()
	go func() {
		if c, acceptErr := ln.Accept(); acceptErr == nil {
			defer c.Close()
			time.Sleep(150 * time.Millisecond)
		}
	}()
	c, err := net.DialTimeout("tcp", ln.Addr().String(), time.Second)
	if err != nil {
		t.Fatalf("dial local: %v", err)
	}
	_ = c.SetReadDeadline(time.Now().Add(15 * time.Millisecond))
	_, realTimeoutErr := c.Read(make([]byte, 1))
	_ = c.Close()
	if realTimeoutErr == nil {
		t.Fatal("expected synthetic i/o timeout")
	}

	makeMember := func(tag string) *memberState {
		entry := mgr.Register(monitor.NodeInfo{Tag: tag, Name: tag})
		entry.RecordSuccessWithLatency(20 * time.Millisecond)
		shared := acquireSharedState(tag)
		shared.attachEntry(entry)
		return &memberState{
			tag:      tag,
			outbound: &timeoutDialOutbound{err: realTimeoutErr},
			entry:    entry,
			shared:   shared,
		}
	}

	logger := &capturePoolLogger{ContextLogger: log.NewNOPFactory().Logger()}
	p := &poolOutbound{
		mode:    modeAuto,
		logger:  logger,
		monitor: mgr,
		members: []*memberState{makeMember("node-a"), makeMember("node-b"), makeMember("node-c")},
		options: Options{
			Mode:              modeAuto,
			FailureThreshold:  3,
			BlacklistDuration: time.Hour,
			MaxRetries:        2,
		},
	}

	// 10 requests to one dead destination -> each retries 2x (3 attempts = 30 failures total).
	dst := M.ParseSocksaddrHostPort("dead-dst.example", 5244)
	for i := 0; i < 10; i++ {
		if _, err := p.DialContext(context.Background(), N.NetworkTCP, dst); err == nil {
			t.Fatalf("iteration %d unexpectedly succeeded", i)
		}
	}

	diag := mgr.ConnectionDiagnostics()
	if diag.TotalFailures != 30 {
		t.Fatalf("TotalFailures = %d, want 30", diag.TotalFailures)
	}
	if diag.RetryAttempts != 20 {
		t.Fatalf("RetryAttempts = %d, want 20", diag.RetryAttempts)
	}
	if diag.ByCategory[monitor.ConnErrorIOTimeout] != 30 {
		t.Fatalf("ByCategory[io_timeout] = %d, want 30", diag.ByCategory[monitor.ConnErrorIOTimeout])
	}
	if diag.SuppressedLogs == 0 {
		t.Fatalf("expected duplicate timeout logs to be coalesced, got suppressed_logs=0")
	}
	if len(diag.TopTargets) == 0 || diag.TopTargets[0].Key != "dead-dst.example:5244" || diag.TopTargets[0].Count != 30 {
		t.Fatalf("unexpected TopTargets: %+v", diag.TopTargets)
	}

	// Count correlated info logs: must preserve first occurrence without emitting 29 identical copies.
	correlatedLines := 0
	for _, line := range logger.infos {
		if strings.Contains(line, "failed across multiple proxies") {
			correlatedLines++
		}
	}
	if correlatedLines != 1 {
		t.Fatalf("correlated destination log lines = %d, want 1 (first preserved, repeats coalesced)", correlatedLines)
	}

	// Genuine multi-destination failure must still blacklist and emit blacklist WARN immediately.
	m := p.members[0]
	p.recordFailure(m, N.NetworkTCP, realTimeoutErr, "one.example:443")
	p.recordFailure(m, N.NetworkTCP, realTimeoutErr, "two.example:443")
	p.recordFailure(m, N.NetworkTCP, realTimeoutErr, "three.example:443")
	if !m.shared.isTransportBlacklisted(N.NetworkTCP, time.Now()) {
		t.Fatal("genuine broken node was not blacklisted")
	}
	foundBlacklistWarn := false
	for _, line := range logger.warns {
		if strings.Contains(line, "blacklisted") {
			foundBlacklistWarn = true
			break
		}
	}
	if !foundBlacklistWarn {
		t.Fatalf("blacklist transition WARN was suppressed: %v", logger.warns)
	}
}

func TestTrackedConnNormalCancelIgnoredWhileSyntheticReadTimeoutRecorded(t *testing.T) {
	ResetSharedStateStore()
	defer ResetSharedStateStore()

	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer mgr.Stop()

	// 1) Normal context.Canceled before close does not penalize node.
	cancelCount := 0
	failCount := 0
	c1 := &trackedConn{
		onNormalCancel:       func() { cancelCount++ },
		onUnconfirmedFailure: func(error) { failCount++ },
	}
	c1.wrote.Store(true)
	c1.reportUnconfirmedFailure(context.Canceled)
	c1.reportUnconfirmedFailure(net.ErrClosed)
	if cancelCount != 1 || failCount != 0 {
		t.Fatalf("normal cancel/close handling: cancelCount=%d failCount=%d, want 1/0", cancelCount, failCount)
	}

	// 2) Real synthetic local TCP socket read timeout after write IS still recorded as failure.
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	defer ln.Close()
	serverReady := make(chan net.Conn, 1)
	go func() {
		if sc, acceptErr := ln.Accept(); acceptErr == nil {
			serverReady <- sc
		}
	}()
	rawClient, err := net.DialTimeout("tcp", ln.Addr().String(), time.Second)
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	serverConn := <-serverReady
	defer serverConn.Close()

	entry := mgr.Register(monitor.NodeInfo{Tag: "stream-node", Name: "Stream Node"})
	shared := acquireSharedState("stream-node")
	shared.attachEntry(entry)
	p := &poolOutbound{
		logger:  log.NewNOPFactory().Logger(),
		monitor: mgr,
		options: Options{FailureThreshold: 3, BlacklistDuration: time.Hour},
	}
	member := &memberState{tag: "stream-node", entry: entry, shared: shared}
	wrapped := p.wrapConn(rawClient, member, N.NetworkTCP, "silent-origin.example:443")
	defer wrapped.Close()

	if _, err := wrapped.Write([]byte("GET / HTTP/1.1\r\n\r\n")); err != nil {
		t.Fatalf("write: %v", err)
	}
	_ = wrapped.SetReadDeadline(time.Now().Add(20 * time.Millisecond))
	if _, err := wrapped.Read(make([]byte, 16)); err == nil {
		t.Fatal("expected synthetic read i/o timeout")
	}

	if snap := entry.Snapshot(); snap.FailureCount != 1 {
		t.Fatalf("real stream read timeout was not recorded: %+v", snap)
	}
	diag := mgr.ConnectionDiagnostics()
	if diag.BySource["pool_stream"] != 1 || diag.ByCategory[monitor.ConnErrorIOTimeout] != 1 {
		t.Fatalf("expected pool_stream io_timeout diagnostic, got %+v", diag)
	}
}
