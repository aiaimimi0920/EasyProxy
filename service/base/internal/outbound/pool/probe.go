package pool

import (
	"bufio"
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"strings"
	"time"

	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/adapter"
	E "github.com/sagernet/sing/common/exceptions"
	N "github.com/sagernet/sing/common/network"
)

const maxProbeFallbackReserve = 5 * time.Second

func httpProbeTargetContext(ctx context.Context, conn net.Conn, target monitor.ProbeTargetSpec, skipCertVerify ...bool) (time.Duration, error) {
	ctx, progress := monitor.WithProbeProgress(ctx)
	stopContextInterrupt := context.AfterFunc(ctx, func() {
		_ = conn.SetDeadline(time.Now())
	})
	defer stopContextInterrupt()
	_ = conn.SetDeadline(probeOperationDeadline(ctx, 10*time.Second))
	defer conn.SetDeadline(time.Time{})
	probeConn := conn
	host := target.Host
	hostHeader := target.HostHdr
	if hostHeader == "" {
		hostHeader = target.Host
	}
	if target.Scheme == "https" {
		serverName := target.Dst.Fqdn
		if serverName == "" {
			serverName = host
		}
		insecure := len(skipCertVerify) > 0 && skipCertVerify[0]
		tlsConn := tls.Client(conn, &tls.Config{
			ServerName:         serverName,
			InsecureSkipVerify: insecure,
		})
		progress.Mark(monitor.ProbeTLS)
		if err := tlsConn.Handshake(); err != nil {
			return 0, fmt.Errorf("tls handshake: %w", err)
		}
		probeConn = tlsConn
	}

	path := target.Path
	if path == "" {
		path = "/"
	}
	req := fmt.Sprintf("HEAD %s HTTP/1.1\r\nHost: %s\r\nConnection: keep-alive\r\nUser-Agent: EasyProxy-URLTest/1.0\r\nAccept: */*\r\n\r\n", path, hostHeader)
	reader := bufio.NewReader(probeConn)
	progress.Mark(monitor.ProbeHTTP)
	firstDuration, firstStatus, err := performHTTPProbeRequest(ctx, probeConn, reader, req)
	if err != nil {
		return 0, err
	}
	// A warm request measures latency; it must not hide a refusal or consume
	// the remaining budget of an already rejected target.
	if err := validateProbeStatus(target, firstStatus); err != nil {
		return 0, err
	}
	progress.Mark(monitor.ProbeWarmHTTP)
	secondDuration, secondStatus, secondErr := performHTTPProbeRequest(ctx, probeConn, reader, req)
	if secondErr == nil {
		if err := validateProbeStatus(target, secondStatus); err != nil {
			return 0, err
		}
		return secondDuration, nil
	}
	return firstDuration, nil
}

func performHTTPProbeRequest(ctx context.Context, conn net.Conn, reader *bufio.Reader, request string) (time.Duration, int, error) {
	_ = conn.SetWriteDeadline(probeOperationDeadline(ctx, 5*time.Second))
	start := time.Now()
	if _, err := conn.Write([]byte(request)); err != nil {
		return 0, 0, fmt.Errorf("write request: %w", err)
	}
	_ = conn.SetReadDeadline(probeOperationDeadline(ctx, 10*time.Second))
	statusLine, err := reader.ReadString('\n')
	if err != nil {
		return 0, 0, fmt.Errorf("read response: %w", err)
	}
	duration := time.Since(start)
	status, err := probeHTTPStatus(statusLine)
	if err != nil {
		return 0, 0, err
	}
	for {
		line, err := reader.ReadString('\n')
		if err != nil {
			return 0, 0, fmt.Errorf("read response headers: %w", err)
		}
		if line == "\r\n" || line == "\n" {
			break
		}
	}
	return duration, status, nil
}

func probeOperationDeadline(ctx context.Context, maximum time.Duration) time.Time {
	deadline := time.Now().Add(maximum)
	if contextDeadline, ok := ctx.Deadline(); ok && contextDeadline.Before(deadline) {
		return contextDeadline
	}
	return deadline
}

func nextProbeTargetContext(parent context.Context, remainingTargets int) (context.Context, context.CancelFunc) {
	deadline, hasDeadline := parent.Deadline()
	if !hasDeadline || remainingTargets <= 1 {
		return context.WithCancel(parent)
	}
	remaining := time.Until(deadline)
	if remaining <= 0 {
		return context.WithCancel(parent)
	}
	evenBudget := remaining / time.Duration(remainingTargets)
	fallbackReserve := remaining - evenBudget
	// Long-lived connectors need more than an even slice, while fallbacks still
	// need a bounded chance to run before the node deadline.
	if fallbackReserve > maxProbeFallbackReserve {
		fallbackReserve = maxProbeFallbackReserve
	}
	return context.WithTimeout(parent, remaining-fallbackReserve)
}

func validateProbeStatus(target monitor.ProbeTargetSpec, status int) error {
	if status == 407 {
		return fmt.Errorf("%w: HTTP status %d from %s", monitor.ErrUpstreamAuthenticationRequired, status, probeTargetLabel(target))
	}
	if probeTargetRequiresStrictSuccessStatus(target) {
		if status < 200 || status >= 400 {
			return fmt.Errorf("unexpected HTTP status %d from %s", status, probeTargetLabel(target))
		}
	} else if status < 200 || status >= 500 || isRejectedProbeClientErrorStatus(status) {
		return fmt.Errorf("unexpected HTTP status %d from %s", status, probeTargetLabel(target))
	}
	return nil
}

func isRejectedProbeClientErrorStatus(status int) bool {
	switch status {
	case 400, 401, 403, 429:
		return true
	default:
		return false
	}
}

func probeTargetRequiresStrictSuccessStatus(target monitor.ProbeTargetSpec) bool {
	host := strings.ToLower(strings.TrimSpace(target.Host))
	requestPath, _, _ := strings.Cut(target.Path, "?")
	path := strings.ToLower(strings.TrimSpace(requestPath))
	if path == "/generate_204" || strings.HasSuffix(path, "/generate_204") || path == "/connecttest.txt" || path == "/robots.txt" {
		return true
	}
	switch host {
	case "auth.openai.com":
		return path == "" || strings.HasPrefix(path, "/")
	case "platform.openai.com":
		return strings.HasPrefix(path, "/login")
	case "chatgpt.com", "www.chatgpt.com":
		return strings.HasPrefix(path, "/auth/")
	default:
		return false
	}
}

func (p *poolOutbound) makeProbeFunc(member *memberState) func(ctx context.Context) (time.Duration, error) {
	if p.monitor == nil {
		return nil
	}
	return func(ctx context.Context) (time.Duration, error) {
		// 每次执行时动态获取最新的探测目标
		targets, ok := p.monitor.ProbeTargets()
		if !ok {
			return 0, E.New("probe target not configured")
		}

		duration, err := p.runProbeTargetsForMember(ctx, member, targets)
		return duration, err
	}
}

// makeProbeByTagFunc creates a probe function that works before member initialization
func (p *poolOutbound) makeProbeByTagFunc(tag string) func(ctx context.Context) (time.Duration, error) {
	if p.monitor == nil {
		return nil
	}
	return func(ctx context.Context) (time.Duration, error) {
		// 每次执行时动态获取最新的探测目标
		targets, ok := p.monitor.ProbeTargets()
		if !ok {
			return 0, E.New("probe target not configured")
		}

		// Ensure members are initialized
		p.mu.Lock()
		if len(p.members) == 0 {
			if err := p.initializeMembersLocked(); err != nil {
				p.mu.Unlock()
				return 0, err
			}
		}

		// Find the member by tag
		var member *memberState
		for _, m := range p.members {
			if m.tag == tag {
				member = m
				break
			}
		}
		p.mu.Unlock()

		if member == nil {
			return 0, E.New("member not found: ", tag)
		}

		duration, err := p.runProbeTargetsForMember(ctx, member, targets)
		return duration, err
	}
}

func normalizeLocalProbeHost(host string) string {
	trimmed := strings.TrimSpace(host)
	switch trimmed {
	case "", "0.0.0.0", "::", "[::]":
		return "127.0.0.1"
	default:
		return trimmed
	}
}

func (p *poolOutbound) memberProbeProxyAddress(member *memberState) string {
	if member == nil {
		return ""
	}
	meta, ok := p.options.Metadata[member.tag]
	if !ok || meta.Port == 0 {
		return ""
	}
	// Pool-mode members all advertise the same shared listener. Probing through
	// it selects an arbitrary pool member, so the result cannot describe the
	// member currently being checked. Only dedicated per-node listeners may be
	// used as the preferred probe path; pool members must use their raw outbound.
	if strings.EqualFold(strings.TrimSpace(meta.Mode), "pool") {
		return ""
	}
	host := normalizeLocalProbeHost(meta.ListenAddress)
	return net.JoinHostPort(host, strconv.Itoa(int(meta.Port)))
}

func (p *poolOutbound) runProbeTargetsForMember(ctx context.Context, member *memberState, targets []monitor.ProbeTargetSpec) (time.Duration, error) {
	if member != nil {
		targets = filterProbeTargetsForMember(p.options.Metadata[member.tag], targets)
	}
	if member != nil && member.outbound != nil {
		return p.runProbeTargets(ctx, member.outbound, targets)
	}
	if proxyAddress := p.memberProbeProxyAddress(member); proxyAddress != "" {
		return p.runProbeTargetsViaHTTPProxy(ctx, proxyAddress, targets)
	}
	return 0, E.New("member probe failed: missing outbound and local proxy metadata")
}

func dialContextTCP(ctx context.Context, address string) (net.Conn, error) {
	dialer := &net.Dialer{}
	return dialer.DialContext(ctx, "tcp", address)
}

func connectHTTPProxy(ctx context.Context, conn net.Conn, target monitor.ProbeTargetSpec) error {
	stopContextInterrupt := context.AfterFunc(ctx, func() {
		_ = conn.SetDeadline(time.Now())
	})
	defer stopContextInterrupt()

	host := target.Host
	if host == "" {
		host = target.Dst.AddrString()
	}
	port := target.Port
	if port == 0 {
		port = target.Dst.Port
	}
	authority := net.JoinHostPort(host, strconv.Itoa(int(port)))
	req := fmt.Sprintf("CONNECT %s HTTP/1.1\r\nHost: %s\r\nProxy-Connection: Keep-Alive\r\nUser-Agent: EasyProxy-Probe/1.0\r\n\r\n", authority, authority)

	_ = conn.SetWriteDeadline(probeOperationDeadline(ctx, 5*time.Second))
	if _, err := conn.Write([]byte(req)); err != nil {
		return fmt.Errorf("write CONNECT request: %w", err)
	}

	_ = conn.SetReadDeadline(probeOperationDeadline(ctx, 10*time.Second))
	reader := bufio.NewReader(conn)
	statusLine, err := reader.ReadString('\n')
	if err != nil {
		return fmt.Errorf("read CONNECT response: %w", err)
	}
	status, err := probeHTTPStatus(statusLine)
	if err != nil {
		return fmt.Errorf("CONNECT: %w", err)
	}
	if status < 200 || status >= 300 {
		if status == 407 {
			return fmt.Errorf("%w: CONNECT status %d for %s", monitor.ErrUpstreamAuthenticationRequired, status, authority)
		}
		return fmt.Errorf("unexpected CONNECT status %d for %s", status, authority)
	}
	for {
		line, err := reader.ReadString('\n')
		if err != nil {
			return fmt.Errorf("read CONNECT headers: %w", err)
		}
		if line == "\r\n" || line == "\n" {
			break
		}
	}
	_ = conn.SetDeadline(time.Time{})
	return nil
}

func (p *poolOutbound) runProbeTargetsViaHTTPProxy(ctx context.Context, proxyAddress string, targets []monitor.ProbeTargetSpec) (time.Duration, error) {
	ctx, progress := monitor.WithProbeProgress(ctx)
	var errs []string
	for index, target := range targets {
		if err := ctx.Err(); err != nil {
			errs = append(errs, err.Error())
			break
		}
		targetCtx, cancel := nextProbeTargetContext(ctx, len(targets)-index)
		start := time.Now()
		progress.Mark(monitor.ProbeLocalDial)
		conn, err := dialContextTCP(targetCtx, proxyAddress)
		if err != nil {
			progress.Failed(err)
			cancel()
			errs = append(errs, fmt.Sprintf("%s proxy dial: %v", probeTargetLabel(target), err))
			continue
		}
		progress.Mark(monitor.ProbeConnect)
		err = connectHTTPProxy(targetCtx, conn, target)
		if err != nil {
			progress.Failed(err)
			conn.Close()
			cancel()
			if errors.Is(err, monitor.ErrUpstreamAuthenticationRequired) {
				return 0, err
			}
			errs = append(errs, fmt.Sprintf("%s proxy connect: %v", probeTargetLabel(target), err))
			continue
		}
		if target.Scheme == "tcp" {
			conn.Close()
			cancel()
			return time.Since(start), nil
		}
		duration, err := httpProbeTargetContext(targetCtx, conn, target, p.shouldSkipProbeTLSVerify())
		conn.Close()
		cancel()
		if err != nil {
			if errors.Is(err, monitor.ErrUpstreamAuthenticationRequired) {
				return 0, err
			}
			progress.Failed(err)
			errs = append(errs, fmt.Sprintf("%s proxy probe: %v", probeTargetLabel(target), err))
			continue
		}
		return duration, nil
	}
	return 0, progress.Failure(ctx, "all proxy probe targets failed: "+strings.Join(errs, " | "))
}

func fixedEndpointDialTimeout(err error, endpoint netip.AddrPort) bool {
	// Follow only a single cause: a joined failure can include a different hop.
	for cause := err; cause != nil; cause = errors.Unwrap(cause) {
		if _, multiple := cause.(interface{ Unwrap() []error }); multiple {
			return false
		}
	}
	var op *net.OpError
	if !endpoint.IsValid() || errors.Is(err, context.Canceled) || !errors.As(err, &op) ||
		op.Op != "dial" || (op.Net != "tcp" && op.Net != "tcp4") || !op.Timeout() {
		return false
	}
	addr, ok := op.Addr.(*net.TCPAddr)
	if !ok || addr == nil || addr.Port != int(endpoint.Port()) {
		return false
	}
	return addr.AddrPort().Addr().Unmap() == endpoint.Addr()
}

func (p *poolOutbound) runProbeTargets(ctx context.Context, outbound adapter.Outbound, targets []monitor.ProbeTargetSpec) (time.Duration, error) {
	ctx, progress := monitor.WithProbeProgress(ctx)
	endpoint := p.options.Metadata[outbound.Tag()].ProbeEndpoint
	firstDialTimedOut := false
	var errs []string
	for index, target := range targets {
		if err := ctx.Err(); err != nil {
			errs = append(errs, err.Error())
			break
		}
		targetCtx, cancel := nextProbeTargetContext(ctx, len(targets)-index)
		start := time.Now()
		progress.Mark(monitor.ProbeDial)
		conn, err := outbound.DialContext(targetCtx, N.NetworkTCP, target.Dst)
		if err != nil {
			cancel()
			if classified := upstreamProxyError(outbound, err); errors.Is(classified, monitor.ErrUpstreamAuthenticationRequired) {
				return 0, classified
			}
			progress.Failed(err)
			// Give a transient failure a second independent dial. Do not spend
			// every remaining fallback on the same unreachable first hop.
			if len(targets) > 2 && index < 2 && endpoint.IsValid() && fixedEndpointDialTimeout(err, endpoint) {
				if firstDialTimedOut {
					return 0, fmt.Errorf("%w; %w", monitor.ErrRepeatedUpstreamDialTimeout, progress.Failure(ctx, "remaining targets skipped"))
				}
				firstDialTimedOut = true
			}
			errs = append(errs, fmt.Sprintf("%s dial: %v", probeTargetLabel(target), err))
			continue
		}
		if target.Scheme == "tcp" {
			conn.Close()
			cancel()
			return time.Since(start), nil
		}
		duration, err := httpProbeTargetContext(targetCtx, conn, target, p.shouldSkipProbeTLSVerify())
		conn.Close()
		cancel()
		if err != nil {
			if errors.Is(err, monitor.ErrUpstreamAuthenticationRequired) {
				return 0, err
			}
			progress.Failed(err)
			errs = append(errs, fmt.Sprintf("%s probe: %v", probeTargetLabel(target), err))
			continue
		}
		return duration, nil
	}
	return 0, progress.Failure(ctx, "all probe targets failed: "+strings.Join(errs, " | "))
}
