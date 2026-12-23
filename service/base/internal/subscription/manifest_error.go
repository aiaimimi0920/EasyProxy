package subscription

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
)

// Logs and both refresh status fields use Error(). Never render a URL error
// (which includes path/query credentials) or arbitrary transport/body text.
// Unwrap preserves timeout classification and cancellation for the retry loop.
type manifestIOError struct {
	stage string
	cause error
}

func (e *manifestIOError) Unwrap() error { return e.cause }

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
