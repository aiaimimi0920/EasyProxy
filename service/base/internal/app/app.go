package app

import (
	"context"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"easy_proxies/internal/boxmgr"
	"easy_proxies/internal/config"
	"easy_proxies/internal/dispatch"
	"easy_proxies/internal/gateway"
	"easy_proxies/internal/monitor"
	"easy_proxies/internal/profile"
	"easy_proxies/internal/routerule"
	"easy_proxies/internal/store"
	"easy_proxies/internal/subscription"
)

// Run installs interactive process signal handling and runs the service.
func Run(ctx context.Context, cfg *config.Config) error {
	runCtx, stop := signal.NotifyContext(ctx, syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	return RunWithContext(runCtx, cfg)
}

// RunWithContext runs the service until its caller cancels the context.
// Platform service managers use this entry point so they own shutdown signals.
func RunWithContext(ctx context.Context, cfg *config.Config) error {
	// ── 1. Open SQLite store ──
	dbPath := cfg.DatabasePath
	if dbPath == "" {
		dbPath = filepath.Join(filepath.Dir(cfg.FilePath()), "data", "data.db")
	}

	// Ensure the directory for the database file exists
	if dir := filepath.Dir(dbPath); dir != "." {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return fmt.Errorf("create database directory %q: %w", dir, err)
		}
	}

	dataStore, err := store.Open(dbPath)
	if err != nil {
		return fmt.Errorf("open database: %w", err)
	}
	defer dataStore.Close()

	// ── 2. Load nodes from Store into config (if any exist) ──
	if err := loadNodesFromStore(ctx, cfg, dataStore); err != nil {
		log.Printf("⚠️ Failed to load nodes from store: %v", err)
	}

	// ── 3. Build monitor config ──
	proxyUsername := cfg.Listener.Username
	proxyPassword := cfg.Listener.Password
	if cfg.Mode == "multi-port" || cfg.Mode == "hybrid" {
		proxyUsername = cfg.MultiPort.Username
		proxyPassword = cfg.MultiPort.Password
	}

	monitorCfg := monitor.Config{
		Enabled:        cfg.ManagementEnabled(),
		Listen:         cfg.Management.Listen,
		ProbeTarget:    cfg.Management.ProbeTarget,
		ProbeTargets:   cfg.Management.ProbeTargets,
		Password:       cfg.Management.Password,
		ProxyUsername:  proxyUsername,
		ProxyPassword:  proxyPassword,
		ExternalIP:     cfg.ExternalIP,
		SkipCertVerify: cfg.SkipCertVerify,

		LongLivedMinUptime:      cfg.Routing.LongLived.MinUptime,
		LongLivedMinSuccessRate: cfg.Routing.LongLived.MinSuccessRate,
	}

	// ── 4. Bootstrap runtime-only sources before initial startup ──
	logLevel := newAppLogLevelTracker(cfg.LogLevel)
	subMgr := subscription.New(
		cfg,
		nil,
		subscription.WithStore(dataStore),
		subscription.WithLogger(appComponentLogger{prefix: "subscription", level: logLevel}),
	)
	defer subMgr.Stop()

	if shouldBootstrapRuntimeSources(cfg) {
		if err := subMgr.BootstrapRuntimeNodes(); err != nil {
			return fmt.Errorf("bootstrap source sync runtime nodes: %w", err)
		}
	}

	profileMgr, err := profile.NewManager(ctx, cfg, dataStore)
	if err != nil {
		return fmt.Errorf("start profile manager: %w", err)
	}
	defer profileMgr.Close()

	// ── 5. Create and start BoxManager ──
	boxMgr := boxmgr.New(
		cfg,
		monitorCfg,
		boxmgr.WithStore(dataStore),
		boxmgr.WithProfiles(profileMgr),
		boxmgr.WithLogger(appComponentLogger{prefix: "boxmgr", level: logLevel}),
	)
	if bootstrapped := subMgr.BootstrappedEphemeralNodes(); len(bootstrapped) > 0 {
		boxMgr.SetEphemeralNodes(bootstrapped)
	} else {
		boxMgr.SetEphemeralNodes(filterEphemeralNodes(cfg.Nodes))
	}
	if err := boxMgr.PrepareMonitor(ctx); err != nil {
		return fmt.Errorf("prepare monitor server: %w", err)
	}

	// Wire up monitor server endpoints before startup so the management API
	// can report status immediately instead of waiting for the initial probe
	// cycle to finish.
	if server := boxMgr.MonitorServer(); server != nil {
		server.SetConfig(cfg)
		server.SetStore(dataStore)
		server.SetSubscriptionRefresher(subMgr)
		server.SetSourceSyncReporter(subMgr)
		server.SetConnectorManager(subMgr)
		server.SetProfileManager(profileMgr)
	}

	// Attach the subscription manager now so any later refresh uses the live
	// box manager, but keep the actual background loop start until after the
	// initial sing-box instance is running.
	subMgr.SetBoxManager(boxMgr)
	boxMgr.AddConfigListener(&appLogLevelSync{level: logLevel})
	boxMgr.AddConfigListener(profileMgr)
	boxMgr.AddConfigListener(subMgr)

	if err := boxMgr.Start(ctx); err != nil {
		return fmt.Errorf("start box manager: %w", err)
	}
	defer boxMgr.Close()

	// ── 6. Attach and start SubscriptionManager ──
	// Always created so it can dynamically respond to config changes
	// (e.g., user enables subscriptions via WebUI). The manager's internal
	// refresh loop checks config state to decide when to actually refresh.
	subMgr.Start()

	// ── 6b. Start the smart dispatch entry (opt-in via routing.enabled). When
	// disabled this is a no-op and the plain pool inbound keeps serving all
	// traffic exactly as before. When enabled the dispatcher takes over the
	// proxy entry, performing rule-based splitting + strategy node selection
	// while sharing the same underlying pool. The controller also lets the
	// management API hot-apply rule/strategy edits and coordinates dispatcher
	// topology transactionally around future box reloads.
	routingCtl := NewRoutingController(ctx, boxMgr, WithProfileRuntime(profileMgr))
	defer routingCtl.Stop()
	boxMgr.AddReloadLifecycleListener(routingCtl)
	boxMgr.AddConfigListener(routingCtl)
	if server := boxMgr.MonitorServer(); server != nil {
		server.SetRoutingController(routingCtl)
	}
	if err := routingCtl.StartState(boxMgr.CurrentReloadState()); err != nil {
		return fmt.Errorf("start smart routing controller: %w", err)
	}

	// Transparent gateway is a separate ingress. It reuses the routing
	// controller when enabled and falls back to the pool-only router otherwise.
	gatewayMgr := gateway.NewManager(nil, nil, func(gatewayCfg config.GatewayConfig) *dispatch.TransparentRouter {
		fallback := routerule.NormalizePolicy(gatewayCfg.Routing.NoAvailableProxyPolicy)
		if router := routingCtl.TransparentRouter(fallback); router != nil {
			return router
		}
		return dispatch.NewTransparentRouter(dispatch.TransparentRouterConfig{
			DialTimeout:            30 * time.Second,
			NoAvailableProxyPolicy: fallback,
		}, boxMgr, nil, dispatchLogger{})
	})
	gatewayMgr.SetTunStatsProvider(func() (gateway.TunStats, bool) {
		stats, ok := boxMgr.GatewayRouteStats()
		if !ok {
			return gateway.TunStats{}, false
		}
		return gateway.TunStats{
			ActiveConnections: stats.Active,
			DirectConnections: stats.Direct,
			ProxyConnections:  stats.Proxy,
			DirectFallbacks:   stats.NoNodeFallback,
		}, true
	})
	boxMgr.AddReloadLifecycleListener(gatewayMgr)
	if err := gatewayMgr.Start(ctx, cfg.Gateway); err != nil {
		return fmt.Errorf("start transparent gateway: %w", err)
	}
	if server := boxMgr.MonitorServer(); server != nil {
		server.SetGatewayReporter(gatewayMgr)
	}
	defer gatewayMgr.Stop()

	// ── 7. Start periodic stats flush ──
	statsCtx, statsCancel := context.WithCancel(ctx)
	defer statsCancel()
	go periodicStatsFlush(statsCtx, boxMgr, dataStore)

	// ── 8. Wait for the caller to request shutdown ──
	<-ctx.Done()
	fmt.Println("Context cancelled, initiating graceful shutdown...")

	// ── 9. Graceful shutdown ──
	// Note: boxMgr.Close() and subMgr.Stop() are handled by their defers above.
	// Flush stats one final time using a bounded context.
	shutdownCtx, shutdownCancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer shutdownCancel()

	fmt.Println("Flushing stats before shutdown...")
	flushStatsToStore(shutdownCtx, boxMgr, dataStore)

	fmt.Println("Waiting for connections to drain...")
	select {
	case <-time.After(2 * time.Second):
		fmt.Println("Graceful shutdown completed")
	case <-shutdownCtx.Done():
		fmt.Println("Shutdown timeout exceeded, forcing exit")
	}

	return nil
}

// loadNodesFromStore replaces config.Nodes with nodes from the Store.
// If the Store is empty, seeds it with whatever nodes config already has
// (from config.yaml inline nodes or subscription fetch), then returns.
func loadNodesFromStore(ctx context.Context, cfg *config.Config, s store.Store) error {
	nodes, err := s.ListNodes(ctx, store.NodeFilter{})
	if err != nil {
		return fmt.Errorf("list nodes from store: %w", err)
	}

	if len(nodes) == 0 {
		// Store is empty — seed it with the nodes that config already loaded
		// (inline nodes, subscription fetch, manual nodes, etc.)
		if len(cfg.Nodes) > 0 {
			log.Printf("[app] store is empty, seeding %d nodes from config", len(cfg.Nodes))
			if err := seedStoreFromConfig(ctx, cfg, s); err != nil {
				log.Printf("⚠️ Failed to seed store from config: %v", err)
			}
		} else {
			log.Printf("[app] no nodes in store and no nodes in config")
		}
		return nil
	}

	// Merge enabled persistent local nodes from store into the current config.
	// Subscription-derived runtime nodes remain in memory only and are preserved
	// from cfg.Nodes instead of being restored from the store.
	configNodes := cloneConfigNodes(cfg.Nodes)
	byURI := make(map[string]int, len(configNodes))
	for idx, node := range configNodes {
		byURI[node.URI] = idx
	}

	// Collect URIs of disabled nodes to remove in a single pass
	disabledURIs := make(map[string]struct{})
	for _, n := range nodes {
		if !store.IsPersistentNodeSource(n.Source) {
			continue
		}
		if !n.Enabled {
			if _, ok := byURI[n.URI]; ok {
				disabledURIs[n.URI] = struct{}{}
			}
		}
	}
	if len(disabledURIs) > 0 {
		filtered := make([]config.NodeConfig, 0, len(configNodes))
		for _, node := range configNodes {
			if _, disabled := disabledURIs[node.URI]; !disabled {
				filtered = append(filtered, node)
			}
		}
		configNodes = filtered
		byURI = make(map[string]int, len(configNodes))
		for idx, node := range configNodes {
			byURI[node.URI] = idx
		}
	}

	for _, n := range nodes {
		if !store.IsPersistentNodeSource(n.Source) {
			continue
		}
		if !n.Enabled {
			continue
		}
		nodeCfg := config.NodeConfig{
			Name:     n.Name,
			URI:      n.URI,
			Port:     n.Port,
			Username: n.Username,
			Password: n.Password,
			Source:   config.NodeSource(n.Source),
		}
		if idx, ok := byURI[nodeCfg.URI]; ok {
			configNodes[idx] = nodeCfg
			continue
		}
		configNodes = append(configNodes, nodeCfg)
		byURI[nodeCfg.URI] = len(configNodes) - 1
	}

	if len(configNodes) > 0 {
		cfg.Nodes = configNodes
		log.Printf("[app] merged %d nodes from store into runtime config", len(configNodes))
	}

	return nil
}

// seedStoreFromConfig writes all cfg.Nodes into the Store as a bulk upsert.
// This is called once on first startup when the database is empty.
func seedStoreFromConfig(ctx context.Context, cfg *config.Config, s store.Store) error {
	var storeNodes []store.Node
	for _, n := range cfg.Nodes {
		if n.Source == config.NodeSourceSubscription || n.Source == config.NodeSourceManifest || n.Source == config.NodeSourceFallback {
			continue
		}
		source := string(n.Source)
		if source == "" {
			source = store.NodeSourceInline
		}
		storeNodes = append(storeNodes, store.Node{
			URI:      n.URI,
			Name:     n.Name,
			Source:   source,
			Port:     n.Port,
			Username: n.Username,
			Password: n.Password,
			Enabled:  true,
		})
	}

	if err := s.BulkUpsertNodes(ctx, storeNodes); err != nil {
		return fmt.Errorf("bulk upsert seed nodes: %w", err)
	}

	log.Printf("[app] seeded %d nodes into store", len(storeNodes))
	return nil
}

func shouldBootstrapRuntimeSources(cfg *config.Config) bool {
	if cfg == nil {
		return false
	}
	if len(cfg.Subscriptions) > 0 {
		return true
	}
	if hasEnabledBootstrapConnectors(cfg.Connectors) {
		return true
	}
	if !cfg.SourceSync.Enabled {
		return false
	}
	return strings.TrimSpace(cfg.SourceSync.ManifestURL) != "" || len(cfg.SourceSync.FallbackSubscriptions) > 0
}

func hasEnabledBootstrapConnectors(connectors []config.ConnectorSourceConfig) bool {
	for _, connector := range connectors {
		if connector.Enabled && !connector.TemplateOnly && strings.TrimSpace(connector.Input) != "" {
			return true
		}
	}
	return false
}

func filterEphemeralNodes(nodes []config.NodeConfig) []config.NodeConfig {
	var ephemeral []config.NodeConfig
	for _, node := range nodes {
		if !store.IsPersistentNodeSource(string(node.Source)) {
			ephemeral = append(ephemeral, node)
		}
	}
	return ephemeral
}

func cloneConfigNodes(nodes []config.NodeConfig) []config.NodeConfig {
	if len(nodes) == 0 {
		return nil
	}
	cloned := make([]config.NodeConfig, len(nodes))
	copy(cloned, nodes)
	return cloned
}

// periodicStatsFlush periodically writes in-memory node stats to the Store.
func periodicStatsFlush(ctx context.Context, boxMgr *boxmgr.Manager, s store.Store) {
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			flushStatsToStore(ctx, boxMgr, s)
		}
	}
}

// flushStatsToStore writes current node stats from monitor to the Store.
func flushStatsToStore(ctx context.Context, boxMgr *boxmgr.Manager, s store.Store) {
	mgr := boxMgr.MonitorManager()
	if mgr == nil {
		return
	}

	snapshots := mgr.Snapshot()
	if len(snapshots) == 0 {
		return
	}

	// Build URI/name -> node ID lookup from store
	storeNodes, err := s.ListNodes(ctx, store.NodeFilter{})
	if err != nil {
		log.Printf("[app] stats flush: failed to list store nodes: %v", err)
		return
	}
	uriToID := make(map[string]int64, len(storeNodes))
	nameToID := make(map[string]int64, len(storeNodes))
	for _, n := range storeNodes {
		uriToID[n.URI] = n.ID
		nameToID[n.Name] = n.ID
	}

	var updates []store.StatsUpdate
	for _, snap := range snapshots {
		nodeID, ok := uriToID[snap.URI]
		if !ok {
			nodeID, ok = nameToID[snap.Name]
		}
		if !ok || nodeID == 0 {
			continue
		}

		updates = append(updates, store.StatsUpdate{
			NodeID:               nodeID,
			FailureCount:         snap.FailureCount,
			SuccessCount:         snap.SuccessCount,
			TrafficSuccessCount:  snap.TrafficSuccessCount,
			Blacklisted:          snap.Blacklisted,
			BlacklistedUntil:     snap.BlacklistedUntil,
			LastError:            snap.LastError,
			LastFailureAt:        snap.LastFailure,
			LastSuccessAt:        snap.LastSuccess,
			LastTrafficSuccessAt: snap.LastTrafficSuccessAt,
			LastProbeAt:          snap.LastProbeAt,
			LastProbeSuccessAt:   snap.LastProbeSuccessAt,
			LastLatencyMs:        snap.LastLatencyMs,
			Available:            snap.Available,
			InitialCheckDone:     snap.InitialCheckDone,
			TotalUploadBytes:     snap.TotalUpload,
			TotalDownloadBytes:   snap.TotalDownload,
		})
	}

	if len(updates) > 0 {
		if err := s.BatchUpdateStats(ctx, updates); err != nil {
			log.Printf("[app] stats flush failed: %v", err)
		}
	}
}
