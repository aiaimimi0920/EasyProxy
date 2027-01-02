package config

import "strings"

// IsManagedRuntimeNode excludes Guest, connectors and user-defined sources.
func IsManagedRuntimeNode(kind, ref string) bool {
	id, managed := strings.CutPrefix(ref, "manifest:proxy_runtime_node_")
	return kind == "proxy_uri" && managed && id != "" && strings.Trim(id, "0123456789") == ""
}
