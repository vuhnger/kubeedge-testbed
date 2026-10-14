package main

import (
	"context"
	"net"
	"sort"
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

type DNSAnswer struct {
	Address string `json:"address"`
}

type DNSLayer struct {
	Resolve ResolveFunc
	Host    string
}

func (DNSLayer) Name() string {
	return "dns"
}

func (layer DNSLayer) Sample(ctx context.Context) LayerSample {
	addresses, err := layer.Resolve(ctx, fullyQualified(layer.Host))
	sort.Strings(addresses)

	answers := make([]DNSAnswer, 0, len(addresses))
	for _, address := range addresses {
		answers = append(answers, DNSAnswer{Address: address})
	}
	return LayerSample{Items: answers, Err: err}
}
