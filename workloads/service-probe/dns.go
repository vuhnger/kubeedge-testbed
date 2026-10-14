package main

import (
	"context"
	"net"
	"strings"
)

type ResolveFunc func(ctx context.Context, host string) ([]string, error)

func ResolverAt(server string) *net.Resolver {
	return &net.Resolver{
		PreferGo: true,
		Dial: func(ctx context.Context, network string, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, network, server)
		},
	}
}

func fullyQualified(name string) string {
	if strings.HasSuffix(name, ".") {
		return name
	}
	return name + "."
}
