package monitor

import (
	"context"
	"errors"
	"fmt"
	"net"
	"sync/atomic"
)

// A node deadline may fire before the outbound returns. Keep only phase IDs,
// never a target, URI or remote response, in the concurrent progress record.
type ProbePhase uint32

const (
	ProbeDial ProbePhase = iota + 1
	ProbeLocalDial
	ProbeConnect
	ProbeTLS
	ProbeHTTP
	ProbeWarmHTTP
)

type probeProgressKey struct{}

type ProbeProgress struct {
	phase      atomic.Uint32
	nonTimeout atomic.Bool
}

func WithProbeProgress(ctx context.Context) (context.Context, *ProbeProgress) {
	if p, ok := ctx.Value(probeProgressKey{}).(*ProbeProgress); ok {
		return ctx, p
	}
	p := new(ProbeProgress)
	return context.WithValue(ctx, probeProgressKey{}, p), p
}

func (p *ProbeProgress) Mark(phase ProbePhase) { p.phase.Store(uint32(phase)) }

func (p *ProbeProgress) Failed(err error) {
	var n net.Error
	if errors.Is(err, context.Canceled) || errors.Is(err, ErrUpstreamAuthenticationRequired) || !errors.As(err, &n) || !n.Timeout() {
		p.nonTimeout.Store(true)
	}
}

var errMixedProbe = errors.New("prior non-timeout probe failure")

// ErrRepeatedUpstreamDialTimeout requires two TCP dial timeouts against the
// same configured, direct first hop. Never infer it from upstream error text.
var ErrRepeatedUpstreamDialTimeout = errors.New("upstream TCP dial timed out twice")

func (p *ProbeProgress) deadlineError() error {
	labels := [...]string{"", "dial", "local dial", "proxy CONNECT", "tls handshake", "http probe", "warm http probe"}
	err := context.DeadlineExceeded
	if phase := int(p.phase.Load()); phase > 0 && phase < len(labels) {
		err = fmt.Errorf("%s: %w", labels[phase], err)
	}
	if p.nonTimeout.Load() {
		err = fmt.Errorf("%w; %w", errMixedProbe, err)
	}
	return err
}

// Keep the target diagnostics, but count only a full set of typed timeouts
// towards deferral. Do not infer timeouts from text supplied by an upstream.
func (p *ProbeProgress) Failure(ctx context.Context, detail string) error {
	if errors.Is(ctx.Err(), context.Canceled) {
		return context.Canceled
	}
	if !p.nonTimeout.Load() && p.phase.Load() != 0 {
		return fmt.Errorf("%s: %w", detail, p.deadlineError())
	}
	return errors.New(detail)
}
