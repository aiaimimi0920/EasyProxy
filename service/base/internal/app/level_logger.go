package app

import (
	"log"
	"strings"
	"sync/atomic"

	"easy_proxies/internal/config"
)

const (
	appLogLevelDebug int32 = iota
	appLogLevelInfo
	appLogLevelWarn
	appLogLevelError
	appLogLevelDisabled
)

// appComponentLogger adapts Go standard logging for boxmgr and subscription
// while honoring cfg.LogLevel (including live updates via OnConfigUpdate).
type appComponentLogger struct {
	prefix string
	level  *atomic.Int32
}

func newAppLogLevelTracker(initial string) *atomic.Int32 {
	v := &atomic.Int32{}
	v.Store(parseAppLogLevel(initial))
	return v
}

func parseAppLogLevel(raw string) int32 {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "trace", "debug":
		return appLogLevelDebug
	case "", "info":
		return appLogLevelInfo
	case "warn", "warning":
		return appLogLevelWarn
	case "error", "fatal", "panic":
		return appLogLevelError
	case "disabled", "none", "off", "silent":
		return appLogLevelDisabled
	default:
		return appLogLevelInfo
	}
}

type appLogLevelSync struct {
	level *atomic.Int32
}

func (s *appLogLevelSync) OnConfigUpdate(cfg *config.Config) {
	if s == nil || s.level == nil || cfg == nil {
		return
	}
	cfg.RLock()
	raw := cfg.LogLevel
	cfg.RUnlock()
	s.level.Store(parseAppLogLevel(raw))
}

func (l appComponentLogger) Infof(format string, args ...any) {
	if l.level != nil && l.level.Load() > appLogLevelInfo {
		return
	}
	log.Printf("["+l.prefix+"] "+format, args...)
}

func (l appComponentLogger) Warnf(format string, args ...any) {
	if l.level != nil && l.level.Load() > appLogLevelWarn {
		return
	}
	log.Printf("["+l.prefix+"] WARN: "+format, args...)
}

func (l appComponentLogger) Errorf(format string, args ...any) {
	if l.level != nil && l.level.Load() > appLogLevelError {
		return
	}
	log.Printf("["+l.prefix+"] ERROR: "+format, args...)
}
