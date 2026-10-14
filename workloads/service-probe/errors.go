package main

import (
	"context"
	"errors"
	"io"
	"net"
	"syscall"
)

const (
	errorClassTimeout           = "timeout"
	errorClassRefused           = "refused"
	errorClassUnreachable       = "unreachable"
	errorClassReset             = "reset"
	errorClassClosedEarly       = "closed-early"
	errorClassMalformedResponse = "malformed-response"
	errorClassNxdomain          = "nxdomain"
	errorClassServfail          = "servfail"
	errorClassOverloaded        = "overloaded"
	errorClassUnavailable       = "unavailable"
	errorClassNotFound          = "not-found"
	errorClassOther             = "other"
)

var (
	errMalformedResponse = errors.New("malformed response")
	errUnavailable       = errors.New("unavailable")
	errNotFound          = errors.New("not found")
)

func ClassifyError(err error) string {
	if err == nil {
		return ""
	}

	var dnsError *net.DNSError
	isDNSError := errors.As(err, &dnsError)

	switch {
	case errors.Is(err, errMalformedResponse):
		return errorClassMalformedResponse
	case errors.Is(err, errUnavailable):
		return errorClassUnavailable
	case errors.Is(err, errNotFound):
		return errorClassNotFound
	case isDNSError && dnsError.IsNotFound:
		return errorClassNxdomain
	case isTimeout(err):
		return errorClassTimeout
	case isDNSError:
		return errorClassServfail
	case errors.Is(err, syscall.ECONNREFUSED):
		return errorClassRefused
	case errors.Is(err, syscall.EHOSTUNREACH), errors.Is(err, syscall.ENETUNREACH), errors.Is(err, syscall.EHOSTDOWN):
		return errorClassUnreachable
	case errors.Is(err, syscall.ECONNRESET), errors.Is(err, syscall.EPIPE):
		return errorClassReset
	case errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF):
		return errorClassClosedEarly
	}
	return errorClassOther
}

func isTimeout(err error) bool {
	if errors.Is(err, context.DeadlineExceeded) {
		return true
	}
	var networkError net.Error
	return errors.As(err, &networkError) && networkError.Timeout()
}
