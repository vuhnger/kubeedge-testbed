package main

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

type layerResult struct {
	items     any
	truncated bool
	version   string
	err       error
}

type layer struct {
	name     string
	deadline time.Duration
	sample   func(context.Context) layerResult
}

type StateRecord struct {
	Kind            string    `json:"kind"`
	Layer           string    `json:"layer"`
	NodeName        string    `json:"nodeName"`
	ObservedAt      time.Time `json:"observedAt"`
	MonotonicMillis int64     `json:"monotonicMillis"`
	LatencyMillis   float64   `json:"latencyMillis"`
	ErrorClass      string    `json:"errorClass"`
	Error           string    `json:"error"`
	Service         struct {
		Namespace string `json:"namespace"`
		Name      string `json:"name"`
		Port      int    `json:"port"`
	} `json:"service"`
	Version   string `json:"version"`
	Items     any    `json:"items"`
	Truncated bool   `json:"truncated"`
}

func sampleLayer(ctx context.Context, node string, l layer) StateRecord {
	ctx, cancel := context.WithTimeout(ctx, l.deadline)
	defer cancel()

	start := time.Now()
	record := StateRecord{Kind: "state", Layer: l.name, NodeName: node, ObservedAt: start.UTC(), MonotonicMillis: time.Since(started).Milliseconds()}
	record.Service.Namespace, record.Service.Name, record.Service.Port = namespace, service, port
	result := l.sample(ctx)
	record.LatencyMillis = millis(time.Since(start))
	record.Items, record.Truncated, record.Version = result.items, result.truncated, result.version
	if result.err != nil {
		record.ErrorClass, record.Error = classifyError(result.err), result.err.Error()
	}
	return record
}

func runState(ctx context.Context, logger *slog.Logger) error {
	env, err := requireEnv("NODE_NAME")
	if err != nil {
		return err
	}
	spool, err := OpenSpool(spoolDir + "/convergence.ndjson")
	if err != nil {
		return err
	}
	defer spool.Close()

	host := service + "." + namespace + ".svc.cluster.local"
	layers := []layer{
		{"dns", time.Second, func(ctx context.Context) layerResult { return dnsLayer(ctx, newResolver(dnsServer).LookupHost, host) }},
		{"endpoints", 3 * time.Second, func(ctx context.Context) layerResult { return endpointsLayer(ctx, "http://127.0.0.1:10550") }},
		{"mesh", time.Second, func(context.Context) layerResult { return meshLayer(procRoot) }},
		{"conntrack", time.Second, func(context.Context) layerResult { return conntrackLayer(procRoot, 10000) }},
	}
	var running sync.WaitGroup
	for _, l := range layers {
		running.Go(func() {
			ticker := time.NewTicker(time.Second)
			defer ticker.Stop()
			for {
				select {
				case <-ctx.Done():
					return
				case <-ticker.C:
					if err := spool.Append(sampleLayer(ctx, env[0], l)); err != nil {
						logger.Error("writing state sample failed", "layer", l.name, "error", err)
					}
				}
			}
		})
	}
	running.Wait()
	return nil
}

func dnsLayer(ctx context.Context, resolve func(context.Context, string) ([]string, error), host string) layerResult {
	addresses, err := resolve(ctx, host+".")
	sort.Strings(addresses)
	answers := make([]map[string]string, 0, len(addresses))
	for _, address := range addresses {
		answers = append(answers, map[string]string{"address": address})
	}
	return layerResult{items: answers, err: err}
}

type endpoint struct {
	Address      string `json:"address"`
	Pod          string `json:"pod"`
	EndpointNode string `json:"endpointNode"`
	Ready        bool   `json:"ready"`
}

func endpointsLayer(ctx context.Context, baseURL string) layerResult {
	items := []endpoint{}
	fail := func(err error) layerResult { return layerResult{items: items, err: err} }

	url := fmt.Sprintf("%s/api/v1/namespaces/%s/endpoints/%s", baseURL, namespace, service)
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, http.NoBody)
	if err != nil {
		return fail(err)
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return fail(err)
	}
	defer func() { _ = response.Body.Close() }()
	if response.StatusCode == http.StatusNotFound {
		return fail(fmt.Errorf("%w: %s/%s has no endpoints object", errNotFound, namespace, service))
	}
	if response.StatusCode != http.StatusOK {
		return fail(fmt.Errorf("metaserver answered status %d", response.StatusCode))
	}

	type address struct {
		IP        string
		NodeName  string
		TargetRef struct{ Name string }
	}
	var document struct {
		Metadata struct{ ResourceVersion string }
		Subsets  []struct{ Addresses, NotReadyAddresses []address }
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 4<<20)).Decode(&document); err != nil {
		return fail(fmt.Errorf("%w: %w", errMalformed, err))
	}
	for _, subset := range document.Subsets {
		for ready, addresses := range map[bool][]address{true: subset.Addresses, false: subset.NotReadyAddresses} {
			for _, a := range addresses {
				items = append(items, endpoint{a.IP, a.TargetRef.Name, a.NodeName, ready})
			}
		}
	}
	sort.Slice(items, func(i, j int) bool { return items[i].Address < items[j].Address })
	return layerResult{items: items, version: document.Metadata.ResourceVersion}
}

func scanLines(path string, consume func(line string) (more bool, err error)) error {
	file, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("%w: %s is missing", errUnavailable, path)
	}
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()

	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		if more, err := consume(scanner.Text()); err != nil || !more {
			return err
		}
	}
	return scanner.Err()
}

type meshPeer struct {
	Peer         string `json:"peer"`
	PeerPort     int    `json:"peerPort"`
	Direction    string `json:"direction"`
	TxQueueBytes uint64 `json:"txQueueBytes"`
	RxQueueBytes uint64 `json:"rxQueueBytes"`
	Retransmits  uint64 `json:"retransmits"`
}

func meshLayer(root string) layerResult {
	peers := []meshPeer{}
	for _, table := range []string{"net/tcp", "net/tcp6"} {
		err := scanLines(filepath.Join(root, table), func(line string) (bool, error) {
			peer, isTunnel, err := parseSocket(line)
			if isTunnel {
				peers = append(peers, peer)
			}
			return true, err
		})
		if err != nil && (table == "net/tcp" || !errors.Is(err, errUnavailable)) {
			return layerResult{items: peers, err: err}
		}
	}
	return layerResult{items: peers}
}

func parseSocket(line string) (peer meshPeer, isTunnel bool, err error) {
	const tunnelPort = 20006
	fields := strings.Fields(line)
	if len(fields) < 7 || !strings.HasSuffix(fields[0], ":") || fields[3] != "01" {
		return peer, false, nil
	}
	_, localPort, err := parseHexSocket(fields[1])
	if err != nil {
		return peer, false, err
	}
	peer.Peer, peer.PeerPort, err = parseHexSocket(fields[2])
	if err != nil {
		return peer, false, err
	}
	switch {
	case localPort == tunnelPort:
		peer.Direction = "inbound"
	case peer.PeerPort == tunnelPort:
		peer.Direction = "outbound"
	default:
		return peer, false, nil
	}
	tx, rx, _ := strings.Cut(fields[4], ":")
	for field, target := range map[string]*uint64{tx: &peer.TxQueueBytes, rx: &peer.RxQueueBytes, fields[6]: &peer.Retransmits} {
		if *target, err = strconv.ParseUint(field, 16, 64); err != nil {
			return peer, false, fmt.Errorf("socket line %q: %w", line, err)
		}
	}
	return peer, true, nil
}

func parseHexSocket(field string) (address string, port int, err error) {
	hexAddress, hexPort, _ := strings.Cut(field, ":")
	parsedPort, err := strconv.ParseUint(hexPort, 16, 16)
	raw, hexErr := hex.DecodeString(hexAddress)
	if err != nil || hexErr != nil || (len(raw) != 4 && len(raw) != 16) {
		return "", 0, fmt.Errorf("socket address %q is not a kernel hex address", field)
	}
	for word := 0; word < len(raw); word += 4 {
		slices.Reverse(raw[word : word+4])
	}
	return net.IP(raw).String(), int(parsedPort), nil
}

type conntrackTuple struct {
	Source          string `json:"source"`
	SourcePort      int    `json:"sourcePort"`
	Destination     string `json:"destination"`
	DestinationPort int    `json:"destinationPort"`
}

type conntrackEntry struct {
	Protocol       string         `json:"protocol"`
	State          string         `json:"state"`
	TimeoutSeconds int64          `json:"timeoutSeconds"`
	Original       conntrackTuple `json:"original"`
	Reply          conntrackTuple `json:"reply"`
	Unreplied      bool           `json:"unreplied"`
	Assured        bool           `json:"assured"`
}

func conntrackLayer(root string, maxEntries int) layerResult {
	entries := []conntrackEntry{}
	truncated := false
	err := scanLines(filepath.Join(root, "net/nf_conntrack"), func(line string) (bool, error) {
		entry, err := parseConntrack(line)
		if err != nil || !slices.Contains([]int{5001, 5002, 5003}, entry.Original.DestinationPort) {
			return err == nil, err
		}
		if truncated = len(entries) >= maxEntries; !truncated {
			entries = append(entries, entry)
		}
		return !truncated, nil
	})
	return layerResult{items: entries, truncated: truncated, err: err}
}

func parseConntrack(line string) (entry conntrackEntry, err error) {
	fields := strings.Fields(line)
	if len(fields) <= 5 {
		return entry, fmt.Errorf("line %q has too few fields", line)
	}
	entry.Protocol = fields[2]
	if entry.TimeoutSeconds, err = strconv.ParseInt(fields[4], 10, 64); err != nil {
		return entry, err
	}
	var tuples []conntrackTuple
	for _, field := range fields[5:] {
		key, value, isPair := strings.Cut(field, "=")
		switch {
		case field == "[UNREPLIED]":
			entry.Unreplied = true
		case field == "[ASSURED]":
			entry.Assured = true
		case !isPair && !strings.HasPrefix(field, "["):
			if len(tuples) == 0 && entry.State == "" {
				entry.State = field
			}
		case key == "src":
			tuples = append(tuples, conntrackTuple{Source: value})
		case len(tuples) == 0:
		case key == "dst":
			tuples[len(tuples)-1].Destination = value
		case key == "sport" || key == "dport":
			number, err := strconv.Atoi(value)
			if err != nil {
				return entry, err
			}
			if key == "sport" {
				tuples[len(tuples)-1].SourcePort = number
			} else {
				tuples[len(tuples)-1].DestinationPort = number
			}
		}
	}
	if len(tuples) < 2 {
		return entry, fmt.Errorf("line %q has no reply tuple", line)
	}
	entry.Original, entry.Reply = tuples[0], tuples[1]
	return entry, nil
}
