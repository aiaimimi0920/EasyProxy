package pool

import (
	"fmt"
	"testing"
	"time"

	"easy_proxies/internal/monitor"

	M "github.com/sagernet/sing/common/metadata"
)

// Populate real monitor entries and all three secondary dimensions without
// sharing state with other tests or making any network requests.
func newSelectionTestPool(t testing.TB, size int) *poolOutbound {
	t.Helper()
	mgr, err := monitor.NewManager(monitor.Config{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(mgr.Stop)
	p := &poolOutbound{
		mode:    modeAuto,
		monitor: mgr,
		options: Options{Metadata: make(map[string]MemberMeta, size)},
	}
	for i := 0; i < size; i++ {
		tag := fmt.Sprintf("node-%04d", i)
		meta := MemberMeta{
			SourceRef:      fmt.Sprintf("manifest:%d", i%5),
			ProtocolFamily: "vless",
			NodeMode:       "tls/ws",
			DomainFamily:   fmt.Sprintf("group-%d.example", i%50),
		}
		entry := mgr.Register(monitor.NodeInfo{
			Tag: tag, SourceRef: meta.SourceRef, ProtocolFamily: meta.ProtocolFamily,
			NodeMode: meta.NodeMode, DomainFamily: meta.DomainFamily,
		})
		shared := new(sharedMemberState)
		shared.attachEntry(entry)
		for j := 0; j < 20; j++ {
			entry.RecordSuccessWithLatency(time.Duration(i+1) * time.Millisecond)
		}
		p.options.Members = append(p.options.Members, tag)
		p.options.Metadata[tag] = meta
		p.members = append(p.members, &memberState{
			tag: tag, entry: entry, shared: shared, outbound: defaultRegionUDPOutbound{},
		})
	}
	return p
}

func BenchmarkPickMemberForDestination500(b *testing.B) {
	p := newSelectionTestPool(b, 500)
	destination := M.ParseSocksaddr("target.example:443")
	b.Run("TCPAuto", func(b *testing.B) {
		for i := 0; i < b.N; i++ {
			member, err := p.pickMemberForDestination("tcp", nil, nil, destination)
			if err != nil || member != p.members[0] {
				b.Fatalf("unexpected selection: %v, %v", member, err)
			}
		}
	})
	directive := &SelectionDirective{
		PreferredProtocolFamilies: []string{"hysteria2", "tuic"},
		RequireAvailablePreferred: true,
	}
	b.Run("UDPNoMatchingProtocol", func(b *testing.B) {
		for i := 0; i < b.N; i++ {
			member, err := p.pickMemberForDestination("udp", nil, directive, destination)
			if err == nil || member != nil {
				b.Fatalf("unexpected UDP selection: %v, %v", member, err)
			}
		}
	})
}
