package main

import (
	"context"
	"fmt"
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
	truncated := false
	err := scanProcTable(layer.ProcRoot, conntrackTableFile, func(line string) (bool, error) {
		entry, err := parseConntrackLine(line)
		if err != nil {
			return false, err
		}
		if !layer.watchesPort(entry.Original.DestinationPort) {
			return true, nil
		}
		if len(entries) >= layer.MaxEntries {
			truncated = true
			return false, nil
		}
		entries = append(entries, entry)
		return true, nil
	})
	if err != nil {
		return LayerSample{Items: entries, Err: err}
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
