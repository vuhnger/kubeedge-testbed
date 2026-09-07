package main

import (
	"context"
	"sort"
)

type DNSAnswer struct {
	Address string `json:"address"`
}

type DNSLayer struct {
	Resolve ResolveFunc
	Host    string
}

func (DNSLayer) Name() string {
	return layerDNS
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
