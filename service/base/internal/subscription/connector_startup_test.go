package subscription

import (
	"context"
	"errors"
	"net"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"
)

func TestConnectorStartupReportsChildExit(t *testing.T) {
	const childEnv = "EASYPROXY_TEST_FAILING_CONNECTOR"
	if os.Getenv(childEnv) == "1" {
		os.Exit(23)
	}
	t.Setenv(childEnv, "1")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m := &connectorRuntimeManager{ctx: ctx, logger: defaultLogger{}}
	instance, err := m.startInstance(connectorSpec{
		BinaryPath:  os.Args[0],
		Args:        []string{"-test.run=^TestConnectorStartupReportsChildExit$"},
		DisplayName: "test-closes-before-ready",
		ListenAddr:  "127.0.0.1:0",
	}, 2*time.Second)
	if instance != nil {
		_ = m.stopInstance(instance)
	}
	var exitErr *exec.ExitError
	if instance != nil || !errors.As(err, &exitErr) || exitErr.ExitCode() != 23 ||
		!strings.Contains(err.Error(), "before listening") {
		t.Fatalf("instance=%v err=%v; want original exit code before readiness", instance, err)
	}
}

func TestConnectorReadinessHonorsCanceledContextEvenWithListeningSocket(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	instance := &connectorInstance{
		spec: connectorSpec{ListenAddr: listener.Addr().String()},
		done: make(chan struct{}),
	}
	if err := instance.waitForListen(context.Background(), time.Second); err != nil {
		t.Fatalf("listening socket was not ready: %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := instance.waitForListen(ctx, time.Second); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled wait returned %v", err)
	}
}
