package dispatch

import (
	"context"
	"net"
	"strconv"
	"sync"

	"easy_proxies/internal/monitor"
	"easy_proxies/internal/routerule"
)

type dialFailureLogger struct {
	mu  sync.Mutex
	agg *monitor.ConnLogAggregator
}

func (l *dialFailureLogger) aggregator() *monitor.ConnLogAggregator {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.agg == nil {
		l.agg = monitor.NewConnLogAggregator(0, 0, 0)
	}
	return l.agg
}

func (l *dialFailureLogger) warnDialFailure(
	ctx context.Context,
	logger Logger,
	prefix string,
	host string,
	port uint16,
	policy routerule.Policy,
	err error,
) {
	if logger == nil || err == nil {
		return
	}
	if monitor.IsNormalCancellation(ctx, err) {
		return
	}
	target := monitor.SafeDiagnosticTarget(net.JoinHostPort(host, strconv.Itoa(int(port))))
	category := monitor.ClassifyConnectionError(err)
	if category == monitor.ConnErrorOther {
		logger.Warnf("%s %s [%s] dial failed: %s", prefix, target, policy, category)
		return
	}
	decision := l.aggregator().Observe(monitor.ConnLogKey{
		Source:      prefix + " [" + string(policy) + "]",
		Category:    category,
		Destination: target,
	})
	for _, item := range decision.Evicted {
		if item.Suppressed > 0 {
			logger.Warnf("%s %s summary%s: %s", item.Key.Source, item.Key.Destination, monitor.FormatSuppressedSuffix(item.Suppressed), item.Key.Category)
		}
	}
	if !decision.Emit {
		return
	}
	logger.Warnf("%s %s [%s] dial failed%s: %s", prefix, target, policy, monitor.FormatSuppressedSuffix(decision.Suppressed), category)
}
