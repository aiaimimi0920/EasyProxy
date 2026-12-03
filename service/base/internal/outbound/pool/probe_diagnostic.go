package pool

import (
	"errors"
	"strconv"
	"strings"

	"easy_proxies/internal/monitor"
)

// Probe errors reach both logs and persisted node history. Use the parsed
// destination, never the configured URL's userinfo, path, query or fragment.
func probeTargetLabel(target monitor.ProbeTargetSpec) string {
	if target.Dst.IsValid() {
		if label := monitor.SafeDiagnosticTarget(target.Dst.String()); label != "" {
			return label
		}
	}
	return "probe target"
}

func probeHTTPStatus(line string) (int, error) {
	parts := strings.Fields(line)
	if len(parts) >= 2 && len(parts[1]) == 3 && strings.Trim(parts[1], "0123456789") == "" {
		return strconv.Atoi(parts[1])
	}
	// Malformed peer-supplied response text is not safe diagnostic material.
	return 0, errors.New("invalid HTTP probe status line")
}
