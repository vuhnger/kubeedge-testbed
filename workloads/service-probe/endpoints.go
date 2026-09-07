package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"sort"
)

const (
	maxEndpointsBodyBytes = 4 * 1024 * 1024
	endpointsPathFormat   = "%s/api/v1/namespaces/%s/endpoints/%s"
)

type EndpointAddress struct {
	Address      string `json:"address"`
	Pod          string `json:"pod"`
	EndpointNode string `json:"endpointNode"`
	Ready        bool   `json:"ready"`
}

type endpointsDocument struct {
	Metadata struct {
		ResourceVersion string `json:"resourceVersion"`
	} `json:"metadata"`
	Subsets []struct {
		Addresses         []endpointAddressDocument `json:"addresses"`
		NotReadyAddresses []endpointAddressDocument `json:"notReadyAddresses"`
	} `json:"subsets"`
}

type endpointAddressDocument struct {
	IP        string `json:"ip"`
	NodeName  string `json:"nodeName"`
	TargetRef struct {
		Name string `json:"name"`
	} `json:"targetRef"`
}

func (document endpointsDocument) addresses() []EndpointAddress {
	addresses := make([]EndpointAddress, 0)
	for _, subset := range document.Subsets {
		for _, ready := range subset.Addresses {
			addresses = append(addresses, ready.toEndpointAddress(true))
		}
		for _, notReady := range subset.NotReadyAddresses {
			addresses = append(addresses, notReady.toEndpointAddress(false))
		}
	}
	sort.Slice(addresses, func(earlier, later int) bool {
		return addresses[earlier].Address < addresses[later].Address
	})
	return addresses
}

func (document endpointAddressDocument) toEndpointAddress(ready bool) EndpointAddress {
	return EndpointAddress{
		Address:      document.IP,
		Pod:          document.TargetRef.Name,
		EndpointNode: document.NodeName,
		Ready:        ready,
	}
}

type EndpointsLayer struct {
	Client    *http.Client
	BaseURL   string
	Namespace string
	Service   string
}

func (EndpointsLayer) Name() string {
	return layerEndpoints
}

func (layer EndpointsLayer) Sample(ctx context.Context) LayerSample {
	empty := []EndpointAddress{}

	url := fmt.Sprintf(endpointsPathFormat, layer.BaseURL, layer.Namespace, layer.Service)
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, http.NoBody)
	if err != nil {
		return LayerSample{Items: empty, Err: fmt.Errorf("building the endpoints request: %w", err)}
	}

	response, err := layer.Client.Do(request)
	if err != nil {
		return LayerSample{Items: empty, Err: fmt.Errorf("asking the metaserver: %w", err)}
	}
	defer func() { _ = response.Body.Close() }()

	if response.StatusCode == http.StatusNotFound {
		return LayerSample{Items: empty, Err: fmt.Errorf("%w: %s/%s has no endpoints object", errNotFound, layer.Namespace, layer.Service)}
	}
	if response.StatusCode != http.StatusOK {
		return LayerSample{Items: empty, Err: fmt.Errorf("metaserver answered status %d", response.StatusCode)}
	}

	var document endpointsDocument
	if err := json.NewDecoder(io.LimitReader(response.Body, maxEndpointsBodyBytes)).Decode(&document); err != nil {
		return LayerSample{Items: empty, Err: fmt.Errorf("%w: %w", errMalformedResponse, err)}
	}
	return LayerSample{Items: document.addresses(), Version: document.Metadata.ResourceVersion}
}
