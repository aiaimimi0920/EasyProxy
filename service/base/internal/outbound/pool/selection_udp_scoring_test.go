package pool

import (
	"errors"
	"testing"
	"time"

	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

func TestUDPSelectionScoresAfterProtocolGate(t *testing.T) {
	p := newSelectionTestPool(t, 2)
	destination := M.ParseSocksaddr("target.example:443")
	directive := &SelectionDirective{
		PreferredProtocolFamilies: []string{"vless"},
		RequireAvailablePreferred: true,
	}
	wantMember := func(want *memberState) {
		t.Helper()
		got, err := p.pickMemberForDestination("udp", nil, directive, destination)
		if err != nil || got != want {
			t.Fatalf("wanted %s, got %v, %v", want.tag, got, err)
		}
	}
	// A sibling outside this pool can still degrade the fastest candidate's source.
	peer := p.monitor.Register(monitor.NodeInfo{
		Tag: "peer", SourceRef: p.options.Metadata[p.members[0].tag].SourceRef, ProtocolFamily: "vless",
	})
	peer.MarkInitialCheckDone(false)
	peer.RecordFailure(errors.New("tls handshake: EOF"), "")
	wantMember(p.members[1])
	peer.RecordSuccessWithLatency(time.Millisecond)
	wantMember(p.members[0])
	p.members[0].entry.RecordFailure(monitor.ErrUpstreamAuthenticationRequired, "")
	wantMember(p.members[1])
	directive.PreferredProtocolFamilies = []string{"hysteria2", "tuic"}
	member, err := p.pickMemberForDestination("udp", nil, directive, destination)
	if member != nil || monitor.ClassifyConnectionError(err) != monitor.ConnErrorNoHealthyProxy || p.monitor.ConnectionDiagnostics().BySource["pool_select_udp_protocol"] != 1 {
		t.Fatalf("missing UDP protocol rejection or diagnostics: %v, %v", member, err)
	}
}
