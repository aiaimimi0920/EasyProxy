package subscription

import (
	"bytes"
	"os/exec"
	"strings"
	"time"
)

const connectorLogLineLimit = 64 * 1024

// Let exec own both copy loops so Wait does not close pipes while an external
// reader is still draining them. Bound the wait if a descendant keeps a pipe open.
func (m *connectorRuntimeManager) attachConnectorLogs(cmd *exec.Cmd, name string) func() {
	stdout := &connectorLogWriter{logger: m.logger, name: name, stream: "stdout"}
	stderr := &connectorLogWriter{logger: m.logger, name: name, stream: "stderr"}
	cmd.Stdout, cmd.Stderr = stdout, stderr
	cmd.WaitDelay = time.Second
	return func() {
		stdout.flush()
		stderr.flush()
	}
}

// A single exec copy loop owns each writer until Wait completes.
type connectorLogWriter struct {
	logger       Logger
	name, stream string
	line         []byte
	truncated    bool
}

func (w *connectorLogWriter) Write(data []byte) (int, error) {
	size := len(data)
	for len(data) != 0 {
		line, rest, ended := bytes.Cut(data, []byte{'\n'})
		take := min(len(line), connectorLogLineLimit-len(w.line))
		w.line = append(w.line, line[:take]...)
		w.truncated = w.truncated || take < len(line)
		if ended {
			w.flush()
		}
		data = rest
	}
	return size, nil
}

func (w *connectorLogWriter) flush() {
	line := strings.TrimSpace(string(w.line))
	if w.truncated {
		line += " [truncated]"
	}
	if line != "" {
		if isConnectorWarningLine(line) {
			w.logger.Warnf("[connector:%s:%s] %s", w.name, w.stream, line)
		} else {
			w.logger.Infof("[connector:%s:%s] %s", w.name, w.stream, line)
		}
	}
	w.line = w.line[:0]
	w.truncated = false
}

func isConnectorWarningLine(line string) bool {
	lower := strings.ToLower(line)
	for _, token := range []string{"error", "warn", "fatal", "panic", "失败", "错误", "拒绝", "超时"} {
		if strings.Contains(lower, token) {
			return true
		}
	}
	return false
}
