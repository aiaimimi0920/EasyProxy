package pool

import (
	"context"
	"net"
	"testing"
	"time"

	"easy_proxies/internal/config"
	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/log"
	M "github.com/sagernet/sing/common/metadata"
	N "github.com/sagernet/sing/common/network"
)

type blockingTestOutbound struct {
	wait time.Duration
}

func (b blockingTestOutbound) Type() string           { return "socks" }
func (b blockingTestOutbound) Tag() string            { return "blocking" }
func (b blockingTestOutbound) Network() []string      { return []string{N.NetworkTCP} }
func (b blockingTestOutbound) Dependencies() []string { return nil }
func (b blockingTestOutbound) ListenPacket(context.Context, M.Socksaddr) (net.PacketConn, error) {
	return nil, context.DeadlineExceeded
}
func (b blockingTestOutbound) DialContext(ctx context.Context, _ string, _ M.Socksaddr) (net.Conn, error) {
	if b.wait <= 0 {
		<-ctx.Done()
		return nil, ctx.Err()
	}
	timer := time.NewTimer(b.wait)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-timer.C:
		return nil, context.DeadlineExceeded
	}
}

var _ adapter.Outbound = blockingTestOutbound{}

func TestCloudflareRestrictedTargetAvoidsECHNodesWhenStandardNodeAvailable(t *testing.T) {
	ResetSharedStateStore()
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatal(err)
	}
	p := &poolOutbound{
		mode:   modeSequential,
		sticky: newStickyState(time.Minute),
		logger: log.NewNOPFactory().Logger(),
		options: Options{
			FailureThreshold:  3,
			BlacklistDuration: time.Hour,
			Metadata:          map[string]MemberMeta{},
		},
	}

	echEntry := mgr.Register(monitor.NodeInfo{Tag: "ech-1", CloudflareRestricted: true})
	stdEntry := mgr.Register(monitor.NodeInfo{Tag: "us-1", CloudflareRestricted: false})
	p.members = []*memberState{
		{tag: "ech-1", entry: echEntry, shared: acquireSharedState("ech-1"), outbound: failingOutbound{}},
		{tag: "us-1", entry: stdEntry, shared: acquireSharedState("us-1"), outbound: failingOutbound{}},
	}
	p.options.Metadata["ech-1"] = MemberMeta{CountryISO: "US", CloudflareRestricted: true}
	p.options.Metadata["us-1"] = MemberMeta{CountryISO: "US", CloudflareRestricted: false}

	// Cloudflare IPv4 (104.16.248.249 = cloudflare-dns.com) and OpenAI/ChatGPT domains avoid ECH.
	for _, rawDst := range []string{"104.16.248.249:443", "auth.openai.com:443", "chatgpt.com:443", "cp.cloudflare.com:443"} {
		dst := M.ParseSocksaddr(rawDst)
		got, err := p.pickMemberForDestination("tcp", nil, nil, dst)
		if err != nil || got == nil || got.tag != "us-1" {
			t.Fatalf("pickMemberForDestination(%s) = %v, %v; want us-1", rawDst, got, err)
		}
	}

	// Non-Cloudflare targets can still pick ECH first in sequential order.
	googleDst := M.ParseSocksaddr("connectivitycheck.gstatic.com:443")
	got, err := p.pickMemberForDestination("tcp", nil, nil, googleDst)
	if err != nil || got == nil || got.tag != "ech-1" {
		t.Fatalf("pickMemberForDestination(gstatic) = %v, %v; want ech-1", got, err)
	}

	// Probe target filtering skips cp.cloudflare.com for Cloudflare-restricted ECH members.
	targets := []monitor.ProbeTargetSpec{
		{Host: "cp.cloudflare.com", Dst: M.ParseSocksaddr("cp.cloudflare.com:443")},
		{Host: "connectivitycheck.gstatic.com", Dst: M.ParseSocksaddr("connectivitycheck.gstatic.com:443")},
	}
	filtered := filterProbeTargetsForMember(p.options.Metadata["ech-1"], targets)
	if len(filtered) != 1 || filtered[0].Host != "connectivitycheck.gstatic.com" {
		t.Fatalf("filtered probe targets = %+v; want only gstatic", filtered)
	}
}

func TestTieredDialShortBudgetVsFullAttemptTimeoutPenalty(t *testing.T) {
	ResetSharedStateStore()
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatal(err)
	}
	p := &poolOutbound{
		mode:    modeSequential,
		sticky:  newStickyState(time.Minute),
		monitor: mgr,
		logger:  log.NewNOPFactory().Logger(),
		options: Options{
			FailureThreshold:  2,
			BlacklistDuration: time.Hour,
			Metadata:          map[string]MemberMeta{"us-dead": {CountryISO: "US"}},
		},
	}
	entry := mgr.Register(monitor.NodeInfo{Tag: "us-dead"})
	shared := acquireSharedState("us-dead")
	shared.attachEntry(entry)
	p.members = []*memberState{
		{tag: "us-dead", entry: entry, shared: shared, outbound: blockingTestOutbound{}},
	}
	directive := &SelectionDirective{
		Strategy:       StrategyStable,
		SelectionTiers: []config.SelectionTier{{Kind: "country", Country: "US"}},
	}

	// 1) Truncated caller budget (120ms < minPenaltyAttemptBudget) must NOT penalize member.
	shortCtx, shortCancel := context.WithTimeout(WithDirective(context.Background(), directive), 120*time.Millisecond)
	_, _ = p.DialContext(shortCtx, N.NetworkTCP, M.ParseSocksaddr("1.1.1.1:443"))
	shortCancel()
	if shared.isBlacklisted(time.Now()) || entry.Snapshot().FailureCount != 0 {
		t.Fatalf("truncated budget penalized node: failures=%d blacklisted=%v", entry.Snapshot().FailureCount, shared.isBlacklisted(time.Now()))
	}

	// 2) Full attempt window (>= minPenaltyAttemptBudget, e.g. 3.1s DNS query timeout) MUST record failures and blacklist.
	for i := 0; i < 2; i++ {
		dnsCtx, dnsCancel := context.WithTimeout(WithDirective(context.Background(), directive), 3100*time.Millisecond)
		_, _ = p.DialContext(dnsCtx, N.NetworkTCP, M.ParseSocksaddr("8.8.8.8:443"))
		dnsCancel()
	}
	if !shared.isBlacklisted(time.Now()) {
		t.Fatalf("stalled node on >=3s caller deadline was not blacklisted; failures=%d", entry.Snapshot().FailureCount)
	}
}
