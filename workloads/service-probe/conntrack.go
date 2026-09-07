package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

const (
	conntrackTableFile = "net/nf_conntrack"

	conntrackColumnProtocol       = 2
	conntrackColumnTimeout        = 4
	conntrackFirstColumnAfterFixd = 5
	conntrackTuplesPerEntry       = 2

	conntrackFlagUnreplied = "[UNREPLIED]"
	conntrackFlagAssured   = "[ASSURED]"
)

type ConntrackTuple struct {
	Source          string `json:"source"`
	SourcePort      int    `json:"sourcePort"`
	Destination     string `json:"destination"`
	DestinationPort int    `json:"destinationPort"`
}

type ConntrackEntry struct {
	Protocol       string         `json:"protocol"`
	State          string         `json:"state"`
	TimeoutSeconds int64          `json:"timeoutSeconds"`
	Original       ConntrackTuple `json:"original"`
	Reply          ConntrackTuple `json:"reply"`
	Unreplied      bool           `json:"unreplied"`
	Assured        bool           `json:"assured"`
}

type ConntrackLayer struct {
	ProcRoot     string
	ServicePorts []int
	MaxEntries   int
}

func (ConntrackLayer) Name() string {
	return layerConntrack
}

func (layer ConntrackLayer) Sample(context.Context) LayerSample {
	entries := []ConntrackEntry{}

	path := filepath.Join(layer.ProcRoot, conntrackTableFile)
	file, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return LayerSample{Items: entries, Err: fmt.Errorf("%w: %s is missing", errUnavailable, path)}
	}
	if err != nil {
		return LayerSample{Items: entries, Err: fmt.Errorf("opening %s: %w", path, err)}
	}
	defer func() { _ = file.Close() }()

	truncated := false
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		entry, err := parseConntrackLine(scanner.Text())
		if err != nil {
			return LayerSample{Items: entries, Err: fmt.Errorf("parsing %s: %w", path, err)}
		}
		if !layer.watchesPort(entry.Original.DestinationPort) {
			continue
		}
		if len(entries) >= layer.MaxEntries {
			truncated = true
			break
		}
		entries = append(entries, entry)
	}
	if err := scanner.Err(); err != nil {
		return LayerSample{Items: entries, Err: fmt.Errorf("reading %s: %w", path, err)}
	}
	return LayerSample{Items: entries, Truncated: truncated}
}

func (layer ConntrackLayer) watchesPort(port int) bool {
	for _, watched := range layer.ServicePorts {
		if watched == port {
			return true
		}
	}
	return false
}

func parseConntrackLine(line string) (ConntrackEntry, error) {
	fields := strings.Fields(line)
	if len(fields) <= conntrackFirstColumnAfterFixd {
		return ConntrackEntry{}, fmt.Errorf("line %q has too few fields", line)
	}

	timeout, err := strconv.ParseInt(fields[conntrackColumnTimeout], 10, 64)
	if err != nil {
		return ConntrackEntry{}, fmt.Errorf("timeout %q: %w", fields[conntrackColumnTimeout], err)
	}

	entry := ConntrackEntry{Protocol: fields[conntrackColumnProtocol], TimeoutSeconds: timeout}
	tuples := make([]ConntrackTuple, 0, conntrackTuplesPerEntry)
	for _, field := range fields[conntrackFirstColumnAfterFixd:] {
		if isConntrackFlag(field) {
			entry.Unreplied = entry.Unreplied || field == conntrackFlagUnreplied
			entry.Assured = entry.Assured || field == conntrackFlagAssured
			continue
		}
		key, value, isKeyValue := strings.Cut(field, "=")
		if !isKeyValue {
			if len(tuples) == 0 && entry.State == "" {
				entry.State = field
			}
			continue
		}
		if key == "src" {
			tuples = append(tuples, ConntrackTuple{})
		}
		if len(tuples) == 0 {
			continue
		}
		if err := tuples[len(tuples)-1].assign(key, value); err != nil {
			return ConntrackEntry{}, err
		}
	}
	if len(tuples) < conntrackTuplesPerEntry {
		return ConntrackEntry{}, fmt.Errorf("line %q has no reply tuple", line)
	}
	entry.Original, entry.Reply = tuples[0], tuples[1]
	return entry, nil
}

func isConntrackFlag(field string) bool {
	return strings.HasPrefix(field, "[") && strings.HasSuffix(field, "]")
}

func (tuple *ConntrackTuple) assign(key string, value string) error {
	switch key {
	case "src":
		tuple.Source = value
	case "dst":
		tuple.Destination = value
	case "sport", "dport":
		port, err := strconv.Atoi(value)
		if err != nil {
			return fmt.Errorf("%s %q: %w", key, value, err)
		}
		if key == "sport" {
			tuple.SourcePort = port
		} else {
			tuple.DestinationPort = port
		}
	}
	return nil
}
