package subscription

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"

	"easy_proxies/internal/monitor"
)

// Logs and both refresh status fields use Error(). Never render a URL error
// (which includes path/query credentials) or arbitrary transport/body text.
// Unwrap preserves timeout classification and cancellation for the retry loop.
type manifestIOError struct {
	stage string
	cause error
}

func (e *manifestIOError) Unwrap() error { return e.cause }

// Only emit fixed labels. A URL error can contain credentials in its outer
// message; match the exact transport errors, not substrings of a request URL.
func recordManifestTimeout(stats *monitor.ManifestFetchStats, err error) string {
	var ioErr *manifestIOError
	if errors.As(err, &ioErr) && ioErr.stage == "decode manifest" {
		stats.BodyTimeouts++
		return "body"
	}
	stats.FetchTimeouts++
	var op *net.OpError
	if errors.As(err, &op) && op.Op == "dial" {
		stats.DialTimeouts++
		return "dial"
	}
	for cause := errors.Unwrap(err); cause != nil; cause = errors.Unwrap(cause) {
		switch cause.Error() {
		case "net/http: TLS handshake timeout":
			stats.TLSHandshakeTimeouts++
			return "tls_handshake"
		case "net/http: timeout awaiting response headers", "http2: timeout awaiting response headers":
			stats.HeaderTimeouts++
			return "response_headers"
		}
	}
	return "fetch"
}

func (e *manifestIOError) Error() string {
	var networkErr net.Error
	var syntaxErr *json.SyntaxError
	var typeErr *json.UnmarshalTypeError
	reason := "request failed"
	switch {
	case errors.Is(e.cause, context.Canceled):
		reason = context.Canceled.Error()
	case errors.Is(e.cause, context.DeadlineExceeded):
		reason = context.DeadlineExceeded.Error()
	case errors.As(e.cause, &networkErr) && networkErr.Timeout():
		reason = "network timeout"
	case errors.Is(e.cause, io.EOF), errors.Is(e.cause, io.ErrUnexpectedEOF):
		reason = "incomplete response"
	case errors.As(e.cause, &syntaxErr), errors.As(e.cause, &typeErr):
		reason = "invalid JSON payload"
	}
	return e.stage + ": " + reason
}
