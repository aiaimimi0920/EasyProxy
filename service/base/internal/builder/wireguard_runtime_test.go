//go:build with_wireguard && with_gvisor

package builder

import (
	"context"
	"testing"

	box "github.com/sagernet/sing-box"
	"github.com/sagernet/sing-box/include"
	"github.com/sagernet/sing-box/option"
)

func TestWireGuardRuntimeLoopbackStart(t *testing.T) {
	outbound, err := buildNodeOutbound("local", "wg://"+fixturePrivate+"@127.0.0.1:51820?publickey="+fixturePublic, false)
	if err != nil {
		t.Fatal("failed to construct fixture outbound")
	}
	ctx := box.Context(context.Background(), include.InboundRegistry(), include.OutboundRegistry(),
		include.EndpointRegistry(), include.DNSTransportRegistry(), include.ServiceRegistry())
	instance, err := box.New(box.Options{Context: ctx, Options: option.Options{
		Log: &option.LogOptions{Disabled: true}, Outbounds: []option.Outbound{outbound},
	}})
	if err != nil {
		t.Fatal("failed to create WireGuard box")
	}
	if err := instance.Start(); err != nil {
		t.Fatal("failed to start userspace WireGuard box")
	}
	if err := instance.Close(); err != nil {
		t.Fatal("failed to close WireGuard box")
	}
}
