package pool

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"os"
	"strings"
	"testing"

	"easy_proxies/internal/monitor"
	M "github.com/sagernet/sing/common/metadata"
)

type endpointProbeOutbound struct {
	failingOutbound
	calls               int
	first, second, rest error
}

func (o *endpointProbeOutbound) DialContext(context.Context, string, M.Socksaddr) (net.Conn, error) {
	o.calls++
	err := o.rest
	switch o.calls {
	case 1:
		err = o.first
	case 2:
		err = o.second
	}
	if err != nil {
		return nil, err
	}
	client, server := net.Pipe()
	server.Close()
	return client, nil
}

func TestFixedEndpointDialRetryBudget(t *testing.T) {
	ep := netip.MustParseAddrPort("192.0.2.7:443")
	dial := func(op, addr string) error {
		return fmt.Errorf("wrapped: %w", &net.OpError{Op: op, Net: "tcp", Addr: net.TCPAddrFromAddrPort(netip.MustParseAddrPort(addr)), Err: os.ErrDeadlineExceeded})
	}
	match := dial("dial", ep.String())
	targets := make([]monitor.ProbeTargetSpec, 6)
	for i := range targets {
		targets[i] = monitor.ProbeTargetSpec{Scheme: "tcp", Dst: M.ParseSocksaddr(fmt.Sprintf("probe%d.invalid:443", i))}
	}
	for _, tc := range []struct {
		name                string
		first, second, rest error
		want                int
	}{
		{"same upstream twice", match, match, match, 2},
		{"recovers on second", match, nil, match, 2},
		{"different IP", match, dial("dial", "192.0.2.8:443"), nil, 3},
		{"different port", dial("dial", "192.0.2.7:80"), match, nil, 3},
		{"read", dial("read", ep.String()), match, nil, 3},
		{"unattributed", context.DeadlineExceeded, match, match, 6},
		{"mixed", errors.Join(match, errors.New("refused")), match, nil, 3},
		{"policy denial", match, monitor.ErrUpstreamAuthenticationRequired, nil, 2},
	} {
		t.Run(tc.name, func(t *testing.T) {
			o := &endpointProbeOutbound{first: tc.first, second: tc.second, rest: tc.rest}
			p := poolOutbound{options: Options{Metadata: map[string]MemberMeta{o.Tag(): {ProbeEndpoint: ep}}}}
			_, err := p.runProbeTargets(context.Background(), o, targets)
			if o.calls != tc.want {
				t.Fatalf("got %d dials, want %d: %v", o.calls, tc.want, err)
			}
			if errors.Is(err, monitor.ErrRepeatedUpstreamDialTimeout) != (tc.name == "same upstream twice") {
				t.Fatal("incorrect first-hop evidence", err)
			}
			switch {
			case tc.second == monitor.ErrUpstreamAuthenticationRequired:
				if !errors.Is(err, tc.second) {
					t.Fatal(err)
				}
			case tc.rest != nil && tc.second != nil:
				if !errors.Is(err, context.DeadlineExceeded) {
					t.Fatal(err)
				}
				if tc.want == 2 && (!strings.Contains(err.Error(), "upstream TCP dial") || strings.Contains(err.Error(), ep.String())) {
					t.Fatal(err)
				}
			case err != nil:
				t.Fatal(err)
			}
		})
	}
}
