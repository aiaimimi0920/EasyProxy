package boxmgr

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"sync"
	"syscall"

	"easy_proxies/internal/monitor"
	"easy_proxies/internal/outbound/gatewayroute"
	"easy_proxies/internal/outbound/pool"

	"github.com/sagernet/sing-box/adapter"
	"github.com/sagernet/sing-box/log"
)

type guardedInboundRegistry struct {
	adapter.InboundRegistry
}

func wrapInboundRegistry(base adapter.InboundRegistry) adapter.InboundRegistry {
	if base == nil {
		return nil
	}
	return &guardedInboundRegistry{InboundRegistry: base}
}

func (r *guardedInboundRegistry) Create(ctx context.Context, router adapter.Router, logger log.ContextLogger, tag string, inboundType string, options any) (adapter.Inbound, error) {
	guarded := newInboundGuardLogger(logger, inboundType, monitor.FromContext(ctx))
	return r.InboundRegistry.Create(ctx, router, guarded, tag, inboundType, options)
}

type guardedOutboundRegistry struct {
	adapter.OutboundRegistry
}

func wrapOutboundRegistry(base adapter.OutboundRegistry) adapter.OutboundRegistry {
	if base == nil {
		return nil
	}
	return &guardedOutboundRegistry{OutboundRegistry: base}
}

func (r *guardedOutboundRegistry) CreateOutbound(ctx context.Context, router adapter.Router, logger log.ContextLogger, tag string, outboundType string, options any) (adapter.Outbound, error) {
	if outboundType == pool.Type || outboundType == gatewayroute.Type {
		return r.OutboundRegistry.CreateOutbound(ctx, router, logger, tag, outboundType, options)
	}
	guarded := monitor.NewCoreOutboundLogger(logger, outboundType, tag, monitor.FromContext(ctx))
	return r.OutboundRegistry.CreateOutbound(ctx, router, guarded, tag, outboundType, options)
}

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

func (l *inboundGuardLogger) Error(args ...any) {
	l.ErrorContext(context.Background(), args...)
}

func (l *inboundGuardLogger) ErrorContext(ctx context.Context, args ...any) {
	redacted, isAuth := redactInboundAuthErrorDetailed(args)
	if isAuth {
		l.ContextLogger.ErrorContext(ctx, redacted...)
		return
	}

	err := firstErrorArg(args)
	if isNormalInboundCloseOrCancel(err) {
		if l.monitor != nil {
			l.monitor.RecordConnectionCanceled(l.source)
		}
		l.ContextLogger.DebugContext(ctx, redacted...)
		return
	}

	decision := l.observeInboundFailure(err, redacted)
	l.logEvictedSuppressed(ctx, decision.Evicted)
	if !decision.Emit {
		return
	}
	if decision.Suppressed > 0 {
		withSuffix := make([]any, 0, len(redacted)+1)
		withSuffix = append(withSuffix, redacted...)
		withSuffix = append(withSuffix, monitor.FormatSuppressedSuffix(decision.Suppressed))
		l.ContextLogger.ErrorContext(ctx, withSuffix...)
		return
	}
	l.ContextLogger.ErrorContext(ctx, redacted...)
}

func (l *inboundGuardLogger) DebugContext(ctx context.Context, args ...any) {
	l.ContextLogger.DebugContext(ctx, redactInboundAuthError(args)...)
}

func (l *inboundGuardLogger) observeInboundFailure(err error, redacted []any) monitor.ConnLogDecision {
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
	}, fmt.Sprint(redacted...))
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
			": ",
			item.LastError,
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

// isNormalInboundCloseOrCancel matches expected client disconnects and cancellations
// on inbound accept/handshake paths without masking timeouts or protocol faults.
func isNormalInboundCloseOrCancel(err error) bool {
	if err == nil {
		return false
	}
	return errors.Is(err, context.Canceled) ||
		errors.Is(err, io.EOF) ||
		errors.Is(err, net.ErrClosed) ||
		errors.Is(err, io.ErrClosedPipe) ||
		errors.Is(err, os.ErrClosed) ||
		errors.Is(err, syscall.ECONNRESET) ||
		errors.Is(err, syscall.EPIPE)
}
