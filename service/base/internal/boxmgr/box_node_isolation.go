package boxmgr

import (
	"context"
	"fmt"

	"easy_proxies/internal/builder"
	"easy_proxies/internal/config"

	box "github.com/sagernet/sing-box"
	"github.com/sagernet/sing-box/include"
	"github.com/sagernet/sing-box/option"
)

type builtCandidateNode struct {
	node     config.NodeConfig
	outbound option.Outbound
}

// isolateValidSingBoxNodes filters out individual nodes whose outbound options
// pass URI parsing in builder.Build yet are rejected by sing-box's constructor
// (for example, unsupported Shadowsocks key lengths, malformed WireGuard keys,
// or invalid Reality hex parameters). It runs only on the error fallback path.
func isolateValidSingBoxNodes(ctx context.Context, cfg *config.Config, logger Logger) (*config.Config, bool, error) {
	if cfg == nil || len(cfg.Nodes) == 0 {
		return cfg, false, nil
	}
	if ctx == nil {
		ctx = context.Background()
	}

	probeCtx := box.Context(
		ctx,
		include.InboundRegistry(),
		include.OutboundRegistry(),
		include.EndpointRegistry(),
		include.DNSTransportRegistry(),
		include.ServiceRegistry(),
	)

	candidates := make([]builtCandidateNode, 0, len(cfg.Nodes))
	for idx, node := range cfg.Nodes {
		if node.Disabled {
			continue
		}
		tag := fmt.Sprintf("probe-node-%d", idx)
		out, err := builder.BuildNodeOutbound(tag, node.URI, cfg.SkipCertVerify)
		if err != nil {
			continue
		}
		candidates = append(candidates, builtCandidateNode{node: node, outbound: out})
	}
	if len(candidates) == 0 {
		return cfg, false, nil
	}

	var valid []config.NodeConfig
	var rejected int
	var firstErr error
	var splitCheck func(items []builtCandidateNode)
	splitCheck = func(items []builtCandidateNode) {
		if len(items) == 0 {
			return
		}
		if err := probeSingBoxOutbounds(probeCtx, items); err == nil {
			for _, item := range items {
				valid = append(valid, item.node)
			}
			return
		} else if len(items) == 1 {
			rejected++
			if firstErr == nil {
				firstErr = err
			}
			if logger != nil {
				logger.Warnf("skipping node %q rejected by sing-box constructor: %v", items[0].node.Name, err)
			}
			return
		}
		mid := len(items) / 2
		splitCheck(items[:mid])
		splitCheck(items[mid:])
	}

	splitCheck(candidates)
	if rejected == 0 {
		return cfg, false, nil
	}
	if len(valid) == 0 && !tunDirectFallback(cfg) {
		return nil, true, fmt.Errorf("%w (all %d candidate nodes rejected by sing-box: %v)", builder.ErrNoValidNodes, rejected, firstErr)
	}

	cloned := snapshotConfig(cfg)
	cloned.Nodes = valid
	return cloned, true, nil
}

func probeSingBoxOutbounds(probeCtx context.Context, items []builtCandidateNode) error {
	outbounds := make([]option.Outbound, len(items))
	for i, item := range items {
		outbounds[i] = item.outbound
	}
	inst, err := box.New(box.Options{
		Context: probeCtx,
		Options: option.Options{
			Log:       &option.LogOptions{Disabled: true},
			Outbounds: outbounds,
		},
	})
	if err != nil {
		return err
	}
	_ = inst.Close()
	return nil
}
