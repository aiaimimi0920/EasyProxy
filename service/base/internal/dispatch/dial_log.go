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
	target := net.JoinHostPort(host, strconv.Itoa(int(port)))
	decision := l.aggregator().Observe(monitor.ConnLogKey{
		Source:      prefix,
		Category:    monitor.ClassifyConnectionError(err),
		Destination: target,
	}, err.Error())
	for _, item := range decision.Evicted {
		if item.Suppressed > 0 {
			logger.Warnf("%s %s summary%s: %s", item.Key.Source, item.Key.Destination, monitor.FormatSuppressedSuffix(item.Suppressed), item.LastError)
		}
	}
	if !decision.Emit {
		return
	}
	logger.Warnf("%s %s [%s] dial failed%s: %v", prefix, target, policy, monitor.FormatSuppressedSuffix(decision.Suppressed), err)
}
