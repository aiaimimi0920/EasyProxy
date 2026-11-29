package pool

import (
	"errors"
	"fmt"
	"net"
	"time"

	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/adapter"
	N "github.com/sagernet/sing/common/network"
)

func (p *poolOutbound) shouldSkipProbeTLSVerify() bool {
	return p != nil && p.monitor != nil && p.monitor.SkipCertVerify()
}

func upstreamProxyError(outbound adapter.Outbound, cause error) error {
	// sing's HTTP client returns this exact error only for a CONNECT 407.
	// Do not classify destination 401/403 responses or arbitrary auth messages.
	if outbound != nil && outbound.Type() == "http" && cause != nil && cause.Error() == "authentication required" {
		return fmt.Errorf("%w: %v", monitor.ErrUpstreamAuthenticationRequired, cause)
	}
	return cause
}

func (p *poolOutbound) recordFailure(member *memberState, network string, cause error, destination string) {
	p.recordFailureWithSource(member, network, cause, destination, "pool_dial")
}

func (p *poolOutbound) observeFailureLog(source, memberTag, destination string, cause error, allowCoalesce bool) monitor.ConnLogDecision {
	allowCoalesce = allowCoalesce && monitor.ClassifyConnectionError(cause) != monitor.ConnErrorOther
	if p.monitor != nil {
		_, decision := p.monitor.ObserveConnectionFailure(source, memberTag, destination, cause, allowCoalesce)
		p.logEvictedSuppressed(decision.Evicted)
		return decision
	}
	if !allowCoalesce {
		return monitor.ConnLogDecision{Emit: true}
	}
	p.fallbackLogMu.Lock()
	if p.fallbackLogAgg == nil {
		p.fallbackLogAgg = monitor.NewConnLogAggregator(0, 0, 0)
	}
	agg := p.fallbackLogAgg
	p.fallbackLogMu.Unlock()
	decision := agg.Observe(monitor.ConnLogKey{
		Source:      source,
		Category:    monitor.ClassifyConnectionError(cause),
		Member:      memberTag,
		Destination: destination,
	})
	p.logEvictedSuppressed(decision.Evicted)
	return decision
}

func (p *poolOutbound) logEvictedSuppressed(evicted []monitor.ConnLogFlush) {
	if p.logger == nil {
		return
	}
	for _, item := range evicted {
		if item.Suppressed == 0 {
			continue
		}
		p.logger.Warn(
			"connection failure summary [",
			item.Key.Source,
			"/",
			item.Key.Category,
			"] member=",
			item.Key.Member,
			" destination=",
			item.Key.Destination,
			monitor.FormatSuppressedSuffix(item.Suppressed),
		)
	}
}

func (p *poolOutbound) observeDialBudgetExceeded(member *memberState, destination string, cause error) {
	memberTag := ""
	if member != nil {
		memberTag = member.tag
	}
	decision := p.observeFailureLog("pool_dial", memberTag, destination, cause, true)
	if decision.Emit && p.logger != nil {
		p.logger.Warn(
			"proxy ",
			monitor.SafeDiagnosticMember(memberTag),
			" dial budget exceeded on ",
			monitor.SafeDiagnosticTarget(destination),
			monitor.FormatSuppressedSuffix(decision.Suppressed),
			": ",
			monitor.ClassifyConnectionError(cause),
		)
	}
}

func (p *poolOutbound) recordFailureWithSource(member *memberState, network string, cause error, destination, source string) {
	cause = upstreamProxyError(member.outbound, cause)
	label, target, category := monitor.SafeDiagnosticMember(member.tag), monitor.SafeDiagnosticTarget(destination), monitor.ClassifyConnectionError(cause)
	if member.shared == nil {
		decision := p.observeFailureLog(source, member.tag, destination, cause, !errors.Is(cause, monitor.ErrUpstreamAuthenticationRequired))
		if decision.Emit {
			p.logger.Warn("proxy ", label, " failure (no shared state)", monitor.FormatSuppressedSuffix(decision.Suppressed), ": ", category)
		}
		return
	}

	if !errors.Is(cause, monitor.ErrUpstreamAuthenticationRequired) {
		now := time.Now()
		registry := currentSharedStateRegistry()
		if registry != nil {
			correlated, forgiveTags := registry.destHealth.observeFailure(now, network, destination, member.tag)
			if correlated {
				for _, tag := range forgiveTags {
					if v, ok := registry.states.Load(tag); ok {
						v.(*sharedMemberState).forgiveSingleDestinationFailure(network, destination)
					}
				}
				member.shared.forgiveSingleDestinationFailure(network, destination)
				member.shared.recordObservationOnly(cause, destination)
				decision := p.observeFailureLog(source, "", destination, cause, true)
				if decision.Emit {
					p.logger.Info(
						"destination ",
						target,
						" failed across multiple proxies; skipping node penalty for ",
						label,
						monitor.FormatSuppressedSuffix(decision.Suppressed),
						": ",
						category,
					)
				}
				return
			}
		}

		if p.canVerifyMemberProbe(member) {
			if heldCount, held := member.shared.holdSingleDestinationFailureIfEligible(
				now,
				network,
				cause,
				p.options.FailureThreshold,
				destination,
			); held {
				decision := p.observeFailureLog(source, member.tag, destination, cause, true)
				if decision.Emit {
					p.logger.Warn(
						"proxy ",
						label,
						" single-destination failure ",
						heldCount,
						"/",
						p.options.FailureThreshold,
						" on ",
						target,
						" (verifying node health before blacklist)",
						monitor.FormatSuppressedSuffix(decision.Suppressed),
						": ",
						category,
					)
				}
				p.verifySingleDestMemberHealth(registry, member, network, cause, destination)
				return
			}
		}
	}

	failures, blacklisted, _ := member.shared.recordTransportFailure(network, cause, p.options.FailureThreshold, p.options.BlacklistDuration, destination)
	isAuthErr := errors.Is(cause, monitor.ErrUpstreamAuthenticationRequired)
	decision := p.observeFailureLog(source, member.tag, destination, cause, !blacklisted && !isAuthErr)
	if !decision.Emit {
		return
	}
	suffix := monitor.FormatSuppressedSuffix(decision.Suppressed)
	if blacklisted {
		p.logger.Warn("proxy ", label, " blacklisted for ", p.options.BlacklistDuration, suffix, ": ", category)
	} else {
		p.logger.Warn("proxy ", label, " failure ", failures, "/", p.options.FailureThreshold, suffix, ": ", category)
	}
}

func (p *poolOutbound) recordSuccess(member *memberState, network, destination string) {
	if registry := currentSharedStateRegistry(); registry != nil {
		registry.destHealth.clear(network, destination)
	}
	if member.shared != nil {
		member.shared.recordTransportSuccess(network, destination)
	}
}

func (p *poolOutbound) wrapConn(conn net.Conn, member *memberState, network, destination string) net.Conn {
	return &trackedConn{
		Conn: conn,
		release: func() {
			p.decActive(member)
		},
		onTraffic: func(upload, download int64) {
			if member.shared != nil {
				member.shared.addTraffic(upload, download)
			}
		},
		onConfirmedSuccess: func() {
			p.recordSuccess(member, network, destination)
		},
		onUnconfirmedFailure: func(cause error) {
			p.recordFailureWithSource(member, network, cause, destination, "pool_stream")
		},
		onNormalCancel: func() {
			if p.monitor != nil {
				p.monitor.RecordConnectionCanceled("pool_stream")
			}
		},
	}
}

func (p *poolOutbound) wrapPacketConn(conn net.PacketConn, member *memberState, destination string) net.PacketConn {
	return &trackedPacketConn{
		PacketConn: conn,
		release: func() {
			p.decActive(member)
		},
		onTraffic: func(upload, download int64) {
			if member.shared != nil {
				member.shared.addTraffic(upload, download)
			}
		},
		onConfirmedSuccess: func() {
			p.recordSuccess(member, N.NetworkUDP, destination)
		},
		onUnconfirmedFailure: func(cause error) {
			p.recordFailureWithSource(member, N.NetworkUDP, cause, destination, "pool_stream")
		},
		onNormalCancel: func() {
			if p.monitor != nil {
				p.monitor.RecordConnectionCanceled("pool_stream")
			}
		},
	}
}

func (p *poolOutbound) makeReleaseFunc(member *memberState) func() {
	return func() {
		if member.shared != nil {
			member.shared.forceRelease()
		}
	}
}

// httpProbe performs an HTTP probe through the connection and measures unified
// delay using the same warm keep-alive request semantics as Mihomo URLTest.
