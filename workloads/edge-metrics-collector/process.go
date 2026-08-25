package main

import (
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

const (
	kilobytesToBytes            = 1024
	proportionalSetSizePrefix   = "Pss:"
	residentSetSizeFieldInStatm = 1
	proportionalSetSizeMetric   = "pss"
	residentSetSizeMetric       = "rss"
)

type ProcessMemory struct {
	Name         string `json:"name"`
	ProcessCount int    `json:"processCount"`
	MemoryBytes  uint64 `json:"memoryBytes"`
	Metric       string `json:"metric"`
}

type ProcessProbe struct {
	Root                     string
	SmallestReportedBytes    uint64
	NameForEverythingSmaller string
	PageSizeBytes            uint64
}

func (probe ProcessProbe) Usage() ([]ProcessMemory, error) {
	entries, err := os.ReadDir(probe.Root)
	if err != nil {
		return nil, err
	}

	measured := map[string]*ProcessMemory{}
	for _, entry := range entries {
		if _, isProcess := strconv.Atoi(entry.Name()); isProcess != nil {
			continue
		}
		name, bytes, metric, ok := probe.readOneProcess(entry.Name())
		if !ok || bytes == 0 {
			continue
		}
		probe.addTo(measured, name, bytes, metric)
	}
	return probe.foldSmallOnesTogether(measured), nil
}

func (probe ProcessProbe) addTo(measured map[string]*ProcessMemory, name string, bytes uint64, metric string) {
	if existing, seen := measured[name]; seen {
		existing.ProcessCount++
		existing.MemoryBytes += bytes
		return
	}
	measured[name] = &ProcessMemory{Name: name, ProcessCount: 1, MemoryBytes: bytes, Metric: metric}
}

func (probe ProcessProbe) foldSmallOnesTogether(measured map[string]*ProcessMemory) []ProcessMemory {
	reported := make([]ProcessMemory, 0, len(measured))
	smaller := ProcessMemory{Name: probe.NameForEverythingSmaller, Metric: proportionalSetSizeMetric}

	for _, process := range measured {
		if process.MemoryBytes >= probe.SmallestReportedBytes {
			reported = append(reported, *process)
			continue
		}
		smaller.ProcessCount += process.ProcessCount
		smaller.MemoryBytes += process.MemoryBytes
		if process.Metric != proportionalSetSizeMetric {
			smaller.Metric = residentSetSizeMetric
		}
	}

	if smaller.ProcessCount > 0 {
		reported = append(reported, smaller)
	}
	sort.Slice(reported, func(earlier, later int) bool {
		return reported[earlier].MemoryBytes > reported[later].MemoryBytes
	})
	return reported
}

func (probe ProcessProbe) readOneProcess(pid string) (name string, bytes uint64, metric string, ok bool) {
	name, ok = probe.readName(pid)
	if !ok {
		return "", 0, "", false
	}

	if bytes, ok = probe.readProportionalSetSize(pid); ok {
		return name, bytes, proportionalSetSizeMetric, true
	}
	if bytes, ok = probe.readResidentSetSize(pid); ok {
		return name, bytes, residentSetSizeMetric, true
	}
	return "", 0, "", false
}

func (probe ProcessProbe) readName(pid string) (string, bool) {
	raw, err := os.ReadFile(filepath.Join(probe.Root, pid, "comm"))
	if err != nil {
		return "", false
	}
	name := strings.TrimSpace(string(raw))
	if name == "" {
		return "", false
	}
	return name, true
}

func (probe ProcessProbe) readProportionalSetSize(pid string) (uint64, bool) {
	raw, err := os.ReadFile(filepath.Join(probe.Root, pid, "smaps_rollup"))
	if err != nil {
		return 0, false
	}
	for _, line := range strings.Split(string(raw), "\n") {
		if !strings.HasPrefix(line, proportionalSetSizePrefix) {
			continue
		}
		fields := strings.Fields(line)
		if len(fields) < 2 {
			return 0, false
		}
		kilobytes, err := strconv.ParseUint(fields[1], 10, 64)
		if err != nil {
			return 0, false
		}
		return kilobytes * kilobytesToBytes, true
	}
	return 0, false
}

func (probe ProcessProbe) readResidentSetSize(pid string) (uint64, bool) {
	raw, err := os.ReadFile(filepath.Join(probe.Root, pid, "statm"))
	if err != nil {
		return 0, false
	}
	fields := strings.Fields(string(raw))
	if len(fields) <= residentSetSizeFieldInStatm {
		return 0, false
	}
	pages, err := strconv.ParseUint(fields[residentSetSizeFieldInStatm], 10, 64)
	if err != nil {
		return 0, false
	}
	return pages * probe.PageSizeBytes, true
}
