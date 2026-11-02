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

type StateRecord struct {
	Kind            string    `json:"kind"`
	Layer           string    `json:"layer"`
	NodeName        string    `json:"nodeName"`
	ObservedAt      time.Time `json:"observedAt"`
	MonotonicMillis int64     `json:"monotonicMillis"`
	Error           string    `json:"error"`
	Items           any       `json:"items"`
}

type layer struct {
	name     string
	deadline time.Duration
	sample   func(context.Context) (any, error)
}

func (l layer) record(ctx context.Context, node string) StateRecord {
	ctx, cancel := context.WithTimeout(ctx, l.deadline)
	defer cancel()
	record := StateRecord{Kind: "state", Layer: l.name, NodeName: node, ObservedAt: time.Now().UTC(), MonotonicMillis: time.Since(started).Milliseconds()}
	items, err := l.sample(ctx)
	record.Items = items
	if err != nil {
		record.Error = err.Error()
	}
	return record
}

func runState(ctx context.Context, logger *slog.Logger, node string) error {
	spool, err := openSpool(stateSpoolPath)
	if err != nil {
		return err
	}
	defer func() { _ = spool.Close() }()
	host := service + "." + namespace + ".svc.cluster.local"
	layers := []layer{
		{"dns", time.Second, func(ctx context.Context) (any, error) { return dnsLayer(ctx, newResolver(dnsServer).LookupHost, host) }},
		{"endpoints", 3 * time.Second, func(ctx context.Context) (any, error) { return endpointsLayer(ctx, "http://127.0.0.1:10550") }},
		{"mesh", time.Second, func(context.Context) (any, error) { return meshLayer(procRoot) }},
		{"conntrack", time.Second, func(context.Context) (any, error) { return conntrackLayer(procRoot, 10000) }},
	}
	var running sync.WaitGroup
	for _, l := range layers {
		running.Go(func() {
			every(ctx, time.Second, func() {
				if err := appendRecord(spool, l.record(ctx, node)); err != nil {
					logger.Error("writing state sample failed", "layer", l.name, "error", err)
				}
			})
		})
	}
	running.Wait()
	return nil
}

func dnsLayer(ctx context.Context, resolve func(context.Context, string) ([]string, error), host string) (any, error) {
	addresses, err := resolve(ctx, host+".")
	sort.Strings(addresses)
	answers := make([]map[string]string, 0, len(addresses))
	for _, address := range addresses {
		answers = append(answers, map[string]string{"address": address})
	}
	return answers, err
}

type endpoint struct {
	Address string `json:"address"`
	Pod     string `json:"pod"`
	Ready   bool   `json:"ready"`
}

func endpointsLayer(ctx context.Context, baseURL string) (any, error) {
	items := []endpoint{}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, fmt.Sprintf("%s/api/v1/namespaces/%s/endpoints/%s", baseURL, namespace, service), http.NoBody)
	if err != nil {
		return items, err
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return items, err
	}
	defer func() { _ = response.Body.Close() }()
	if response.StatusCode != http.StatusOK {
		return items, fmt.Errorf("metaserver answered status %d", response.StatusCode)
	}
	type address struct {
		IP        string
		TargetRef struct{ Name string }
	}
	var document struct {
		Subsets []struct{ Addresses, NotReadyAddresses []address }
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 4<<20)).Decode(&document); err != nil {
		return items, fmt.Errorf("malformed response: %w", err)
	}
	for _, subset := range document.Subsets {
		for ready, addresses := range map[bool][]address{true: subset.Addresses, false: subset.NotReadyAddresses} {
			for _, a := range addresses {
				items = append(items, endpoint{a.IP, a.TargetRef.Name, ready})
			}
		}
	}
	sort.Slice(items, func(i, j int) bool { return items[i].Address < items[j].Address })
	return items, nil
}

func scanLines(path string, consume func(line string) (more bool, err error)) error {
	file, err := os.Open(path)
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
	Direction    string `json:"direction"`
	TxQueueBytes uint64 `json:"txQueueBytes"`
	RxQueueBytes uint64 `json:"rxQueueBytes"`
	Retransmits  uint64 `json:"retransmits"`
}

func meshLayer(root string) (any, error) {
	peers := []meshPeer{}
	for _, table := range []string{"net/tcp", "net/tcp6"} {
		err := scanLines(filepath.Join(root, table), func(line string) (bool, error) {
			peer, isTunnel, err := parseSocket(line)
			if isTunnel {
				peers = append(peers, peer)
			}
			return true, err
		})
		if err != nil && (table == "net/tcp" || !errors.Is(err, os.ErrNotExist)) {
			return peers, err
		}
	}
	return peers, nil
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
	var peerPort int
	if peer.Peer, peerPort, err = parseHexSocket(fields[2]); err != nil {
		return peer, false, err
	}
	switch tunnelPort {
	case localPort:
		peer.Direction = "inbound"
	case peerPort:
		peer.Direction = "outbound"
	default:
		return peer, false, nil
	}
	_, err = fmt.Sscanf(fields[4]+" "+fields[6], "%x:%x %x", &peer.TxQueueBytes, &peer.RxQueueBytes, &peer.Retransmits)
	return peer, true, err
}

func parseHexSocket(field string) (string, int, error) {
	var address string
	var port int
	raw, err := hex.DecodeString(strings.Split(field, ":")[0])
	if _, scanErr := fmt.Sscanf(field[strings.LastIndex(field, ":")+1:], "%x", &port); err != nil || scanErr != nil || (len(raw) != 4 && len(raw) != 16) {
		return address, 0, fmt.Errorf("socket address %q is not a kernel hex address", field)
	}
	for word := 0; word < len(raw); word += 4 {
		slices.Reverse(raw[word : word+4])
	}
	return net.IP(raw).String(), port, nil
}

type conntrackEntry struct {
	Original struct {
		Source          string `json:"source"`
		SourcePort      int    `json:"sourcePort"`
		Destination     string `json:"destination"`
		DestinationPort int    `json:"destinationPort"`
	} `json:"original"`
	Unreplied bool `json:"unreplied"`
}

func conntrackLayer(root string, maxEntries int) (any, error) {
	entries := []conntrackEntry{}
	err := scanLines(filepath.Join(root, "net/nf_conntrack"), func(line string) (bool, error) {
		if !strings.Contains(line, "dport=") {
			return true, nil
		}
		entry, err := parseConntrack(line)
		if err != nil || !slices.Contains([]int{5001, 5002, 5003}, entry.Original.DestinationPort) {
			return err == nil, err
		}
		if len(entries) == maxEntries {
			return false, fmt.Errorf("more than %d conntrack entries on the experiment ports", maxEntries)
		}
		entries = append(entries, entry)
		return true, nil
	})
	return entries, err
}

func parseConntrack(line string) (entry conntrackEntry, err error) {
	values := map[string]string{}
	for _, field := range strings.Fields(line) {
		if key, value, ok := strings.Cut(field, "="); ok && values[key] == "" {
			values[key] = value
		}
	}
	entry.Original.Source, entry.Original.Destination = values["src"], values["dst"]
	entry.Original.SourcePort, _ = strconv.Atoi(values["sport"])
	entry.Original.DestinationPort, _ = strconv.Atoi(values["dport"])
	entry.Unreplied = strings.Contains(line, "[UNREPLIED]")
	if entry.Original.Source == "" || entry.Original.Destination == "" || entry.Original.SourcePort == 0 || entry.Original.DestinationPort == 0 {
		err = fmt.Errorf("line %q lacks an original src, dst, sport or dport", line)
	}
	return entry, err
}
