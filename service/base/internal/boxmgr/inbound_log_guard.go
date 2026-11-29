package boxmgr

import (
	"context"
	"errors"
	"net"
	"sync"

	"easy_proxies/internal/monitor"

	"github.com/sagernet/sing-box/log"
)

type inboundGuardLogger struct {
	log.ContextLogger
	source  string
	monitor *monitor.Manager
	mu      sync.Mutex
	agg     *monitor.ConnLogAggregator
}

func newInboundGuardLogger(base log.ContextLogger, inboundType string, mgr *monitor.Manager) log.ContextLogger {
	return &inboundGuardLogger{
		ContextLogger: base,
		source:        "inbound_" + inboundType,
		monitor:       mgr,
	}
}

func (l *inboundGuardLogger) ErrorContext(ctx context.Context, args ...any) {
	redacted, isAuth := redactInboundAuthErrorDetailed(args)
	if isAuth {
		l.ContextLogger.ErrorContext(ctx, redacted...)
		return
	}

	err := firstErrorArg(args)
	if monitor.IsNormalCancellation(ctx, err) {
		if l.monitor != nil {
			l.monitor.RecordConnectionCanceled(l.source)
		}
		l.ContextLogger.DebugContext(ctx, redacted...)
		return
	}

	// Other protocol/lifecycle errors are not necessarily duplicates.
	var timeout net.Error
	if !errors.As(err, &timeout) || !timeout.Timeout() {
		l.ContextLogger.ErrorContext(ctx, redacted...)
		return
	}
	decision := l.observeInboundFailure(err)
	l.logEvictedSuppressed(ctx, decision.Evicted)
	if !decision.Emit {
		return
	}
	if decision.Suppressed > 0 {
		l.ContextLogger.ErrorContext(ctx, "inbound timeout: ", monitor.ClassifyConnectionError(err), monitor.FormatSuppressedSuffix(decision.Suppressed))
		return
	}
	l.ContextLogger.ErrorContext(ctx, "inbound timeout: ", monitor.ClassifyConnectionError(err))
}

func (l *inboundGuardLogger) DebugContext(ctx context.Context, args ...any) {
	l.ContextLogger.DebugContext(ctx, redactInboundAuthError(args)...)
}

func (l *inboundGuardLogger) observeInboundFailure(err error) monitor.ConnLogDecision {
	if l.monitor != nil {
		_, decision := l.monitor.ObserveConnectionFailure(l.source, "", "", err, true)
		return decision
	}
	l.mu.Lock()
	if l.agg == nil {
		l.agg = monitor.NewConnLogAggregator(0, 0, 0)
	}
	agg := l.agg
	l.mu.Unlock()
	category := monitor.ClassifyConnectionError(err)
	if category == "" {
		category = monitor.ConnErrorOther
	}
	return agg.Observe(monitor.ConnLogKey{
		Source:   l.source,
		Category: category,
	})
}

func (l *inboundGuardLogger) logEvictedSuppressed(ctx context.Context, evicted []monitor.ConnLogFlush) {
	for _, item := range evicted {
		if item.Suppressed == 0 {
			continue
		}
		l.ContextLogger.ErrorContext(
			ctx,
			"inbound error summary [",
			item.Key.Source,
			"/",
			item.Key.Category,
			"]",
			monitor.FormatSuppressedSuffix(item.Suppressed),
		)
	}
}

func firstErrorArg(args []any) error {
	for _, arg := range args {
		if err, ok := arg.(error); ok && err != nil {
			return err
		}
	}
	return nil
}
