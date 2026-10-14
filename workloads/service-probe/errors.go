package main

import (
	"errors"
	"io"
	"net"
	"syscall"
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
	var networkError net.Error

	switch {
	case errors.Is(err, errMalformedResponse):
		return "malformed-response"
	case errors.Is(err, errUnavailable):
		return "unavailable"
	case errors.Is(err, errNotFound):
		return "not-found"
	case isDNSError && dnsError.IsNotFound:
		return "nxdomain"
	case errors.As(err, &networkError) && networkError.Timeout():
		return "timeout"
	case isDNSError:
		return "servfail"
	case errors.Is(err, syscall.ECONNREFUSED):
		return "refused"
	case errors.Is(err, syscall.EHOSTUNREACH), errors.Is(err, syscall.ENETUNREACH), errors.Is(err, syscall.EHOSTDOWN):
		return "unreachable"
	case errors.Is(err, syscall.ECONNRESET), errors.Is(err, syscall.EPIPE):
		return "reset"
	case errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF):
		return "closed-early"
	}
	return "other"
}
