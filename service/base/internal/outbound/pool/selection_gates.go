package pool

import N "github.com/sagernet/sing/common/network"

// TCP first relaxes secondary exclusions, then source exclusions. UDP does
// not use either TCP health exclusion. Neither can relax a hard gate.
const (
	relaxNone = iota
	relaxSecondary
	relaxSource
)

// Ordered by hard filter evaluation. The furthest rejection is the gate at
// which the remaining set became empty, not a claim about every member.
type selectionGate uint8

const (
	gateEmpty selectionGate = iota
	gateTag
	gateFingerprint
	gateRegion
	gateAuth
	gateBlacklist
	gateNetwork
	gateProtocol
	gateHealth
	gateFilter
)

func (g selectionGate) source(network string) string {
	prefix := "pool_select_tcp_"
	if network == N.NetworkUDP {
		prefix = "pool_select_udp_"
	}
	return prefix + [...]string{
		gateEmpty:       "empty",
		gateTag:         "tag",
		gateFingerprint: "fingerprint",
		gateRegion:      "region",
		gateAuth:        "auth",
		gateBlacklist:   "blacklist",
		gateNetwork:     "network",
		gateProtocol:    "protocol",
		gateHealth:      "health",
		gateFilter:      "filter",
	}[g]
}
