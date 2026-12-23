package pool

import (
	"context"
	"slices"
	"testing"
	"time"

	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

type countingNetworkOutbound struct {
	failingOutbound
	calls int
}

func (o *countingNetworkOutbound) Network() []string {
	o.calls++
	return []string{"tcp", "udp"}
}

func TestSelectionMissCountsLastHardGateOnce(t *testing.T) {
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer mgr.Stop()
	out := &countingNetworkOutbound{}
	p := &poolOutbound{monitor: mgr, members: []*memberState{{tag: "a", outbound: out}, {tag: "b", outbound: out}}}
	dst := M.ParseSocksaddr("example.invalid:443")
	dir := &SelectionDirective{RequiredTag: "a", Filter: NodeFilter{Countries: []string{"US"}}}
	_, err = p.DialContext(WithDirective(context.Background(), dir), "tcp", dst)
	if monitor.ClassifyConnectionError(err) != monitor.ConnErrorNoHealthyProxy || out.calls != 1 {
		t.Fatalf("got %v after %d network checks", err, out.calls)
	}
	dir = &SelectionDirective{RequiredTag: "private-missing-tag"}
	_, err = p.ListenPacket(WithDirective(context.Background(), dir), dst)
	d := mgr.ConnectionDiagnostics()
	if monitor.ClassifyConnectionError(err) != monitor.ConnErrorNoHealthyProxy || d.TotalFailures != 2 ||
		d.BySource["pool_select_tcp_filter"] != 1 || d.BySource["pool_select_udp_tag"] != 1 || d.ByCategory[monitor.ConnErrorNoHealthyProxy] != 2 ||
		len(d.TopMembers) != 0 || d.SuppressedLogs != 0 {
		t.Fatalf("selection diagnostics = %+v, err = %v", d, err)
	}
}

func TestSingleScanPreservesExclusionOrder(t *testing.T) {
	sources := map[string]monitor.SourceSelectionState{"blocked": {Excluded: true}}
	key := monitor.SecondarySelectionStateKey("ok", monitor.SelectionDimensionProtocolFamily, "http")
	secondary := map[string]monitor.SecondarySelectionState{key: {Excluded: true}}
	for _, tc := range []struct {
		network string
		members string // S = source excluded, D = secondary excluded, H = healthy
		want    []int
	}{
		{"tcp", "SDHDSH", []int{2, 5}},
		{"tcp", "SDDS", []int{1, 2}},
		{"tcp", "SS", []int{0, 1}},
		{"udp", "SDH", []int{0, 1, 2}},
	} {
		p := &poolOutbound{options: Options{Metadata: make(map[string]MemberMeta)}}
		out := &countingNetworkOutbound{}
		for i, kind := range tc.members {
			m := &memberState{tag: string(rune('a' + i)), outbound: out}
			p.members = append(p.members, m)
			meta := MemberMeta{SourceRef: "ok"}
			switch kind {
			case 'S':
				meta.SourceRef = "blocked"
			case 'D':
				meta.ProtocolFamily = "http"
			}
			p.options.Metadata[m.tag] = meta
		}
		got, _ := p.availableMembersLocked(time.Now(), tc.network, nil, sources, secondary, nil, nil)
		var indices []int
		for _, member := range got {
			indices = append(indices, slices.Index(p.members, member))
		}
		if !slices.Equal(indices, tc.want) || out.calls != len(p.members) {
			t.Errorf("%s %s: got %v in %d checks, want %v", tc.network, tc.members, indices, out.calls, tc.want)
		}
	}
}
