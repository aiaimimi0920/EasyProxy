package builder

import (
	"fmt"
	"log"
	"net"
	"strconv"
	"strings"

	"easy_proxies/internal/config"
)

// Collect only numeric diagnostics while building the inbounds. Ports may be sparse.
type listenerPorts struct {
	count    int
	min, max uint16
}

func (p *listenerPorts) add(port uint16) {
	if p.count == 0 || port < p.min {
		p.min = port
	}
	if port > p.max {
		p.max = port
	}
	p.count++
}

func (p listenerPorts) writeTo(b *strings.Builder, prefix string) {
	if p.count > 0 {
		fmt.Fprintf(b, " %s_listeners=%d %s_port_min=%d %s_port_max=%d", prefix, p.count, prefix, p.min, prefix, p.max)
	}
}

// Build has validated cfg.Mode. Never log credentials, arbitrary configuration
// strings or node metadata, even when debug logging is requested.
func logProxySummary(cfg *config.Config, built int, extra, multi listenerPorts) {
	var b strings.Builder
	fmt.Fprintf(&b, "[builder] mode=%s nodes=%d/%d", cfg.Mode, built, len(cfg.Nodes))
	if cfg.Mode != "multi-port" && !cfg.DispatchOwnsPrimaryInbound() {
		fmt.Fprintf(&b, " pool_port=%d", cfg.Listener.Port)
	}
	if cfg.DispatchEnabled() {
		_, rawPort, err := net.SplitHostPort(cfg.DispatchListen())
		if port, parseErr := strconv.ParseUint(rawPort, 10, 16); err == nil && parseErr == nil {
			fmt.Fprintf(&b, " dispatch_port=%d", port)
		} else {
			b.WriteString(" dispatch_port=invalid")
		}
	}
	extra.writeTo(&b, "extra")
	multi.writeTo(&b, "multi")
	log.Print(b.String())
}
