package config

import (
	"errors"
	"fmt"
	"log"
	"net/url"
	"path/filepath"
	"strings"
)

// normalizeNode keeps URI keys and credential defaults identical on startup and reload.
func (c *Config) normalizeNode(idx int) error {
	node := &c.Nodes[idx]
	node.Name = strings.TrimSpace(node.Name)
	node.URI = NormalizeProxyURIInput(strings.TrimSpace(node.URI), c.SourceSync.DefaultDirectProxyScheme)
	if node.URI == "" {
		return fmt.Errorf("node %d is missing uri", idx)
	}
	if node.Name == "" {
		if parsed, err := url.Parse(node.URI); err == nil && parsed.Fragment != "" {
			node.Name = parsed.Fragment
			if decoded, err := url.QueryUnescape(parsed.Fragment); err == nil {
				node.Name = decoded
			}
		}
	}
	if node.Name == "" {
		node.Name = fmt.Sprintf("node-%d", idx)
	}
	if c.Mode != "pool" && node.Username == "" {
		node.Username = c.MultiPort.Username
		node.Password = c.MultiPort.Password
	}
	return nil
}

// Zero signals uint16 exhaustion, not permission to bind an ephemeral port.
func (c *Config) availablePort(start uint16, reserved map[uint16]bool) (uint16, bool) {
	for port := start; port != 0; port++ {
		if !reserved[port] && isPortAvailable(c.MultiPort.Address, port) {
			return port, true
		}
	}
	return 0, false
}

func (c *Config) assignNodePort(node *NodeConfig, cursor *uint16, reserved map[uint16]bool) error {
	if node.Port != 0 {
		return nil
	}
	port := *cursor
	if c.Mode != "pool" {
		var ok bool
		port, ok = c.availablePort(port, reserved)
		if !ok {
			return fmt.Errorf("no available ports found starting from %d", c.MultiPort.BasePort)
		}
		if reserved != nil {
			reserved[port] = true
		}
	}
	node.Port = port
	*cursor = port + 1
	return nil
}

// normalizeInternal re-reads nodes_file when subscriptions are absent. Reload
// skips remote fetches; the caller merges persisted and runtime nodes.
func (c *Config) normalizeInternal(skipSubscriptionFetch bool) error {
	if err := c.applyDefaults(); err != nil {
		return err
	}
	tiers, err := NormalizeSelectionTiers(c.Routing.SelectionTiers)
	if err != nil {
		return err
	}
	c.Routing.SelectionTiers = tiers
	if err := c.normalizeLocalServer(); err != nil {
		return err
	}

	// Mark inline nodes with source
	for idx := range c.Nodes {
		c.Nodes[idx].Source = NodeSourceInline
	}

	// Both startup and reload re-read local nodes unless subscriptions take priority.
	if c.NodesFile != "" && len(c.Subscriptions) == 0 {
		fileNodes, err := loadNodesFromFile(c.NodesFile)
		if err != nil {
			return fmt.Errorf("load nodes from file %q: %w", c.NodesFile, err)
		}
		for idx := range fileNodes {
			fileNodes[idx].Source = NodeSourceFile
		}
		c.Nodes = append(c.Nodes, fileNodes...)
	}

	if skipSubscriptionFetch {
		// Reload stays offline; the caller merges persisted/runtime nodes.
		log.Printf("[config] reload mode: %d inline/file nodes from disk", len(c.Nodes))
	} else {
		// Load nodes from subscriptions (fetched into memory, persisted to Store by app.go)
		if len(c.Subscriptions) > 0 {
			var subNodes []NodeConfig
			subTimeout := c.SubscriptionRefresh.Timeout
			cacheDir := c.SubscriptionCacheDir()
			cacheTTL := c.SubscriptionRefresh.Interval
			for _, subURL := range c.Subscriptions {
				nodes, err := FetchSubscriptionNodes(subURL, subTimeout, cacheDir, cacheTTL)
				if err != nil {
					log.Printf("⚠️ Failed to load subscription %q: %v (skipping)", subURL, err)
					continue
				}
				log.Printf("✅ Loaded %d nodes from subscription", len(nodes))
				subNodes = append(subNodes, nodes...)
			}
			for idx := range subNodes {
				subNodes[idx].Source = NodeSourceSubscription
			}
			c.Nodes = append(c.Nodes, subNodes...)
		}
	}

	// Note: Manual nodes are loaded from SQLite Store by app.go, not from files.

	if len(c.Nodes) == 0 {
		// Not fatal — Store may have nodes from a previous run.
		log.Printf("⚠️ No nodes in config (inline/subscription/file). Will check Store for existing nodes.")
	}
	portCursor := c.MultiPort.BasePort
	for idx := range c.Nodes {
		if err := c.normalizeNode(idx); err != nil {
			return err
		}
		if err := c.assignNodePort(&c.Nodes[idx], &portCursor, nil); err != nil {
			return err
		}
	}
	if c.DatabasePath == "" {
		c.DatabasePath = "data/data.db"
	}
	// Resolve database path relative to config file directory
	if c.filePath != "" && !filepath.IsAbs(c.DatabasePath) {
		c.DatabasePath = filepath.Join(filepath.Dir(c.filePath), c.DatabasePath)
	}

	// Auto-fix port conflicts in hybrid mode (pool port vs multi-port)
	if c.Mode == "hybrid" {
		poolPort := c.Listener.Port
		usedPorts := make(map[uint16]bool)
		usedPorts[poolPort] = true
		for idx := range c.Nodes {
			usedPorts[c.Nodes[idx].Port] = true
		}
		for idx := range c.Nodes {
			if c.Nodes[idx].Port == poolPort {
				// Find next available port
				newPort, ok := c.availablePort(poolPort+1, usedPorts)
				if !ok {
					return fmt.Errorf("no available port for node %q after conflict with pool port %d", c.Nodes[idx].Name, poolPort)
				}
				log.Printf("⚠️  Node %q port %d conflicts with pool port, reassigned to %d", c.Nodes[idx].Name, poolPort, newPort)
				usedPorts[newPort] = true
				c.Nodes[idx].Port = newPort
			}
		}
	}

	return nil
}

// BuildPortMap creates a mapping from node URI to port for existing nodes.
// This is used to preserve port assignments when reloading configuration.
func (c *Config) BuildPortMap() map[string]uint16 {
	if c == nil {
		return nil
	}
	c.RLock()
	defer c.RUnlock()
	portMap := make(map[string]uint16)
	for _, node := range c.Nodes {
		if node.Port > 0 {
			portMap[node.NodeKey()] = node.Port
		}
	}
	return portMap
}

// NormalizeWithPortMap applies defaults and validation, preserving port assignments
// for nodes that exist in the provided port map.
func (c *Config) NormalizeWithPortMap(portMap map[string]uint16) error {
	if err := c.applyDefaults(); err != nil {
		return err
	}
	if err := c.normalizeLocalServer(); err != nil {
		return err
	}

	if len(c.Nodes) == 0 {
		return errors.New("config.nodes cannot be empty (no inline, subscription, or manual nodes available)")
	}

	multiPortMode := c.Mode == "multi-port" || c.Mode == "hybrid"

	// Reserve the pool listener before claiming node ports.
	usedPorts := make(map[uint16]bool)
	if c.Mode == "hybrid" {
		usedPorts[c.Listener.Port] = true
	}
	preservedPorts := make([]bool, len(c.Nodes))

	// First pass: normalize node identities and claim preserved ports. Preserved
	// assignments take priority over stale ports carried by the new config.
	for idx := range c.Nodes {
		if err := c.normalizeNode(idx); err != nil {
			return err
		}

		if multiPortMode {
			nodeKey := c.Nodes[idx].NodeKey()
			if existingPort, ok := portMap[nodeKey]; ok && existingPort > 0 {
				if usedPorts[existingPort] {
					c.Nodes[idx].Port = 0
					log.Printf("Preserved port %d for node %q conflicts with an existing listener or node; reassigning", existingPort, c.Nodes[idx].Name)
				} else {
					c.Nodes[idx].Port = existingPort
					usedPorts[existingPort] = true
					preservedPorts[idx] = true
					log.Printf("✅ Preserved port %d for node %q", existingPort, c.Nodes[idx].Name)
				}
			}
		}
	}

	// Second pass: claim non-preserved ports carried by the new config. A
	// duplicate is cleared so the normal allocator can give it a fresh port.
	if multiPortMode {
		for idx := range c.Nodes {
			port := c.Nodes[idx].Port
			if preservedPorts[idx] || port == 0 {
				continue
			}
			if usedPorts[port] {
				log.Printf("Node %q port %d conflicts with a preserved or earlier node port; reassigning", c.Nodes[idx].Name, port)
				c.Nodes[idx].Port = 0
				continue
			}
			usedPorts[port] = true
		}
	}

	// Third pass: assign new ports for nodes without preserved ports.
	portCursor := c.MultiPort.BasePort
	for idx := range c.Nodes {
		if err := c.assignNodePort(&c.Nodes[idx], &portCursor, usedPorts); err != nil {
			return err
		}
	}

	return nil
}

func (c *Config) normalizeLocalServer() error {
	if c == nil || !c.LocalServer.Enabled {
		return nil
	}
	if c.Mode != "pool" {
		return fmt.Errorf("local_server.enabled requires mode %q", "pool")
	}
	if c.Listener.Protocol != InboundProtocolMixed {
		return fmt.Errorf("local_server.enabled requires listener.protocol %q", InboundProtocolMixed)
	}
	if len(c.ExtraListeners) > 0 {
		return errors.New("local_server.enabled does not support extra_listeners")
	}

	localListen := strings.TrimSpace(c.LocalServer.Listen)
	routingListen := strings.TrimSpace(c.Routing.Listen)
	if localListen != "" && routingListen != "" && localListen != routingListen {
		return fmt.Errorf("local_server.listen %q conflicts with routing.listen %q", localListen, routingListen)
	}

	if c.LocalServer.SharedRevision == 0 {
		c.LocalServer.SharedRevision = 1
	}
	if c.LocalServer.CredentialGeneration == 0 {
		c.LocalServer.CredentialGeneration = 1
	}

	username := strings.TrimSpace(c.LocalServer.Auth.Username)
	if username != "" && !validIdentityToken(username) {
		return fmt.Errorf("local_server.auth.username %q is invalid", c.LocalServer.Auth.Username)
	}

	password := c.LocalServer.Auth.Password
	migratedPassword := false
	if password == "" {
		listenerPassword := c.Listener.Password
		managementPassword := c.Management.Password
		switch {
		case listenerPassword != "" && managementPassword != "" && listenerPassword != managementPassword:
			return errors.New("local_server.auth.password is missing and legacy listener/management passwords conflict")
		case listenerPassword != "":
			password = listenerPassword
		case managementPassword != "":
			password = managementPassword
		default:
			return errors.New("local_server.auth.password is required when local_server.enabled=true")
		}
		migratedPassword = true
	}
	if strings.IndexByte(password, 0) >= 0 {
		return errors.New("local_server.auth.password must not contain NUL")
	}
	if len(password) > 256 {
		return errors.New("local_server.auth.password must be at most 256 bytes")
	}

	if username == "" {
		listenerUsername := strings.TrimSpace(c.Listener.Username)
		if validIdentityToken(listenerUsername) {
			username = listenerUsername
		} else {
			username = "easyproxy"
		}
	}

	c.LocalServer.Auth.Username = username
	c.LocalServer.Auth.Password = password
	if migratedPassword && c.LocalServer.CredentialGeneration < 2 {
		c.LocalServer.CredentialGeneration = 2
	}

	c.Listener.Username = username
	c.Listener.Password = password
	c.Management.Password = password
	return nil
}
