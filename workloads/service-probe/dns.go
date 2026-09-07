package main

import (
	"context"
	"errors"
	"net"
	"strings"
)

type Dialer interface {
	DialContext(ctx context.Context, network string, address string) (net.Conn, error)
}

type ResolveFunc func(ctx context.Context, host string) ([]string, error)

func ResolverAt(server string, dialer Dialer) *net.Resolver {
	return &net.Resolver{
		PreferGo: true,
		Dial: func(ctx context.Context, network string, _ string) (net.Conn, error) {
			return dialer.DialContext(ctx, network, server)
		},
	}
}

func fullyQualified(name string) string {
	if strings.HasSuffix(name, ".") {
		return name
	}
	return name + "."
}

func ClassifyDNSError(err *net.DNSError) string {
	switch {
	case err.IsNotFound:
		return errorClassNxdomain
	case err.IsTimeout, errors.Is(err, context.DeadlineExceeded):
		return errorClassTimeout
	}
	return errorClassServfail
}
