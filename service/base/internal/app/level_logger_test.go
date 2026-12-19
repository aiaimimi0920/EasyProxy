package app

import (
	"bytes"
	"log"
	"strings"
	"testing"

	"easy_proxies/internal/config"
)

func TestAppComponentLoggerHonorsConfiguredAndUpdatedLogLevel(t *testing.T) {
	var buf bytes.Buffer
	origOut := log.Writer()
	origFlags := log.Flags()
	log.SetOutput(&buf)
	log.SetFlags(0)
	defer func() {
		log.SetOutput(origOut)
		log.SetFlags(origFlags)
	}()

	tracker := newAppLogLevelTracker("warn")
	logger := appComponentLogger{prefix: "boxmgr", level: tracker}
	logger.Infof("blacklist health retest completed: 1 healthy probes, 0 failed")
	logger.Warnf("probe failures: %d", 2)

	if strings.Contains(buf.String(), "blacklist health retest completed") {
		t.Fatalf("Infof should be suppressed at warn level, got %q", buf.String())
	}
	if !strings.Contains(buf.String(), "[boxmgr] WARN: probe failures: 2") {
		t.Fatalf("Warnf should be emitted at warn level, got %q", buf.String())
	}

	buf.Reset()
	syncer := &appLogLevelSync{level: tracker}
	syncer.OnConfigUpdate(&config.Config{LogLevel: "info"})
	logger.Infof("health check completed")
	if !strings.Contains(buf.String(), "[boxmgr] health check completed") {
		t.Fatalf("Infof should be emitted after live update to info, got %q", buf.String())
	}
}
