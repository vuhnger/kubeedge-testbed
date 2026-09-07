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
	errOverloaded        = errors.New("overloaded")
	errUnavailable       = errors.New("unavailable")
	errNotFound          = errors.New("not found")
)

var sentinelErrorClasses = []struct {
	err   error
	class string
}{
	{errMalformedResponse, errorClassMalformedResponse},
	{errOverloaded, errorClassOverloaded},
	{errUnavailable, errorClassUnavailable},
	{errNotFound, errorClassNotFound},
}

func ClassifyError(err error) string {
	if err == nil {
		return ""
	}
	for _, sentinel := range sentinelErrorClasses {
		if errors.Is(err, sentinel.err) {
			return sentinel.class
		}
	}

	var dnsError *net.DNSError
	if errors.As(err, &dnsError) {
		return ClassifyDNSError(dnsError)
	}

	switch {
	case isTimeout(err):
		return errorClassTimeout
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
