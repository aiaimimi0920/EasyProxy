package monitor

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/log"
)

type coreLogGuard struct {
	log.ContextLogger
	source         string
	memberTag      string
	monitor        *Manager
	mu             sync.Mutex
	agg            *ConnLogAggregator
	useContextDest bool
}

// NewCoreConnLogger wraps a sing-box ConnectionManager logger so core open/copy
// connection errors separate normal cancellations from faults, record measurable
// per-connection counts in /api/debug, and coalesce duplicate bursts while
// preserving the first occurrence and suppressed counts.
func NewCoreConnLogger(base log.ContextLogger, source, memberTag string, mgr *Manager) log.ContextLogger {
	if base == nil {
		base = log.NewNOPFactory().Logger()
	}
	return &coreLogGuard{
		ContextLogger:  base,
		source:         source,
		memberTag:      strings.TrimSpace(memberTag),
		monitor:        mgr,
		useContextDest: true,
	}
}

// NewCoreOutboundLogger wraps a protocol outbound logger (e.g. direct, vless,
// hysteria2, trojan) so repeated protocol-level warnings/errors are counted and
// bounded without changing routing, timeout, or retry semantics.
func NewCoreOutboundLogger(base log.ContextLogger, outboundType, tag string, mgr *Manager) log.ContextLogger {
	if base == nil {
		base = log.NewNOPFactory().Logger()
	}
	source := "outbound_" + strings.TrimSpace(outboundType)
	if strings.TrimSpace(outboundType) == "" {
		source = "outbound_core"
	}
	return &coreLogGuard{
		ContextLogger:  base,
		source:         source,
		memberTag:      strings.TrimSpace(tag),
		monitor:        mgr,
		useContextDest: true,
	}
}

func (l *coreLogGuard) Error(args ...any) {
	l.ErrorContext(context.Background(), args...)
}

func (l *coreLogGuard) Warn(args ...any) {
	l.WarnContext(context.Background(), args...)
}

func (l *coreLogGuard) ErrorContext(ctx context.Context, args ...any) {
	l.handleFault(ctx, true, args)
}

func (l *coreLogGuard) WarnContext(ctx context.Context, args ...any) {
	l.handleFault(ctx, false, args)
}

func (l *coreLogGuard) handleFault(ctx context.Context, isError bool, args []any) {
	err := extractCoreErrorArg(args)
	if err == nil {
		err = errors.New(fmt.Sprint(args...))
	}
	if IsNormalLocalCloseOrCancel(err) {
		if l.monitor != nil {
			l.monitor.RecordConnectionCanceled(l.source)
		}
		l.ContextLogger.DebugContext(ctx, args...)
		return
	}

	destination := ""
	if l.useContextDest && ctx != nil {
		if meta := adapter.ContextFrom(ctx); meta != nil && meta.Destination.IsValid() {
			destination = meta.Destination.String()
		}
	}

	allowCoalesce := !errors.Is(err, ErrUpstreamAuthenticationRequired)
	decision := l.observeCoreFault(destination, err, allowCoalesce)
	l.emitEvicted(ctx, isError, decision.Evicted)
	if !decision.Emit {
		return
	}
	outArgs := args
	if decision.Suppressed > 0 {
		outArgs = make([]any, 0, len(args)+1)
		outArgs = append(outArgs, args...)
		outArgs = append(outArgs, FormatSuppressedSuffix(decision.Suppressed))
	}
	if isError {
		l.ContextLogger.ErrorContext(ctx, outArgs...)
	} else {
		l.ContextLogger.WarnContext(ctx, outArgs...)
	}
}

func (l *coreLogGuard) observeCoreFault(destination string, err error, allowCoalesce bool) ConnLogDecision {
	if l.monitor != nil {
		_, decision := l.monitor.ObserveConnectionFailure(l.source, l.memberTag, destination, err, allowCoalesce)
		return decision
	}
	if !allowCoalesce {
		return ConnLogDecision{Emit: true}
	}
	l.mu.Lock()
	if l.agg == nil {
		l.agg = NewConnLogAggregator(0, 0, 0)
	}
	agg := l.agg
	l.mu.Unlock()
	category := ClassifyConnectionError(err)
	if category == "" {
		category = ConnErrorOther
	}
	return agg.Observe(ConnLogKey{
		Source:      l.source,
		Category:    category,
		Member:      l.memberTag,
		Destination: sanitizeDiagnosticTarget(destination),
	}, err.Error())
}

func (l *coreLogGuard) emitEvicted(ctx context.Context, isError bool, evicted []ConnLogFlush) {
	for _, item := range evicted {
		if item.Suppressed == 0 {
			continue
		}
		args := []any{
			"core connection error summary [",
			item.Key.Source,
			"/",
			item.Key.Category,
			"] destination=",
			item.Key.Destination,
			FormatSuppressedSuffix(item.Suppressed),
			": ",
			item.LastError,
		}
		if isError {
			l.ContextLogger.ErrorContext(ctx, args...)
		} else {
			l.ContextLogger.WarnContext(ctx, args...)
		}
	}
}

func extractCoreErrorArg(args []any) error {
	for _, arg := range args {
		if err, ok := arg.(error); ok && err != nil {
			return err
		}
	}
	return nil
}
