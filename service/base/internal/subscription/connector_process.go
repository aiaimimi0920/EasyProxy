package subscription

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
)

func (m *connectorRuntimeManager) startInstance(spec connectorSpec, startupTimeout time.Duration) (*connectorInstance, error) {
	ctx, cancel := context.WithCancel(m.ctx)
	cmd := exec.CommandContext(ctx, spec.BinaryPath, spec.Args...)
	cmd.Dir = spec.WorkingDir
	if len(spec.Env) > 0 {
		cmd.Env = append(os.Environ(), spec.Env...)
	}
	flushLogs := m.attachConnectorLogs(cmd, spec.DisplayName)

	if err := cmd.Start(); err != nil {
		cancel()
		return nil, fmt.Errorf("start process: %w", err)
	}

	instance := &connectorInstance{
		spec:   spec,
		cancel: cancel,
		cmd:    cmd,
		done:   make(chan struct{}),
	}

	go func() {
		err := cmd.Wait()
		flushLogs()
		instance.waitErr = err
		close(instance.done)
	}()

	if err := instance.waitForListen(ctx, startupTimeout); err != nil {
		_ = m.stopInstance(instance)
		return nil, err
	}

	m.logger.Infof("started connector %s on %s", spec.DisplayName, spec.ListenAddr)
	return instance, nil
}

func (m *connectorRuntimeManager) stopInstance(instance *connectorInstance) error {
	if instance == nil {
		return nil
	}

	instance.cancel()
	if instance.cmd != nil && instance.cmd.Process != nil {
		_ = instance.cmd.Process.Kill()
	}

	select {
	case <-instance.done:
		if err := instance.waitErr; err != nil && !errors.Is(err, context.Canceled) && !isKilledProcessError(err) {
			return err
		}
	case <-time.After(2 * time.Second):
		return fmt.Errorf("timeout waiting for connector %s to stop", instance.spec.DisplayName)
	}

	m.logger.Infof("stopped connector %s", instance.spec.DisplayName)
	return nil
}

func (i *connectorInstance) isRunning() bool {
	if i == nil {
		return false
	}
	select {
	case <-i.done:
		return false
	default:
		return true
	}
}

func (i *connectorInstance) waitForListen(parent context.Context, timeout time.Duration) error {
	if timeout <= 0 {
		timeout = 10 * time.Second
	}
	ctx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	dialer := net.Dialer{Timeout: 500 * time.Millisecond}
	ticker := time.NewTicker(200 * time.Millisecond)
	defer ticker.Stop()

	for {
		conn, err := dialer.DialContext(ctx, "tcp", i.spec.ListenAddr)
		if err == nil {
			_ = conn.Close()
			if ctx.Err() == nil && i.isRunning() {
				return nil
			}
		}
		select {
		case <-i.done:
			if err := parent.Err(); err != nil {
				return fmt.Errorf("wait for connector on %s: %w", i.spec.ListenAddr, err)
			}
			if i.waitErr == nil {
				return fmt.Errorf("connector exited before listening on %s", i.spec.ListenAddr)
			}
			return fmt.Errorf("connector exited before listening on %s: %w", i.spec.ListenAddr, i.waitErr)
		case <-ctx.Done():
			if err := parent.Err(); err != nil {
				return fmt.Errorf("wait for connector on %s: %w", i.spec.ListenAddr, err)
			}
			return fmt.Errorf("connector listen timeout on %s: %w", i.spec.ListenAddr, ctx.Err())
		case <-ticker.C:
		}
	}
}

func resolveConnectorBinary(configuredPath string) (string, error) {
	if configuredPath != "" {
		path, err := exec.LookPath(configuredPath)
		if err == nil {
			return path, nil
		}
		if filepath.IsAbs(configuredPath) {
			if _, statErr := os.Stat(configuredPath); statErr == nil {
				return configuredPath, nil
			}
		}
		return "", fmt.Errorf("connector binary %q not found", configuredPath)
	}

	candidates := []string{"ech-workers", "ech-win"}
	if runtime.GOOS == "windows" {
		candidates = []string{"ech-workers.exe", "ech-win.exe", "ech-workers", "ech-win"}
	}
	for _, candidate := range candidates {
		if path, err := exec.LookPath(candidate); err == nil {
			return path, nil
		}
	}
	return "", errors.New("ech-workers binary not found in PATH")
}
