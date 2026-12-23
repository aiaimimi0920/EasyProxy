package pool

import (
	"time"

	M "github.com/sagernet/sing/common/metadata"
	N "github.com/sagernet/sing/common/network"
)

func (p *poolOutbound) recordFailure(member *memberState, network string, cause error, destination string) {
	p.recordFailureWithSource(member, network, cause, destination, "pool_dial")
}

func (p *poolOutbound) pickMember(network string, excluded map[string]struct{}, directive *SelectionDirective) (*memberState, error) {
	return p.pickMemberForDestination(network, excluded, directive, M.Socksaddr{})
}

func (s *sharedMemberState) forceReleaseTransport(network string) {
	if network == N.NetworkUDP {
		s.mu.Lock()
		s.udp = transportFailureState{}
		s.mu.Unlock()
		return
	}
	s.entryMu.Lock()
	defer s.entryMu.Unlock()
	s.mu.Lock()
	s.failures = 0
	s.lastFailAt = time.Time{}
	s.failedDests = nil
	s.blacklisted = false
	s.blacklistedUntil = time.Time{}
	s.mu.Unlock()
	if entry := s.entry.Load(); entry != nil {
		entry.ClearBlacklist()
	}
}
