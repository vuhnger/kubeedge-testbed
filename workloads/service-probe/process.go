package main

import (
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

const (
	smallestReportedProcessBytes = 1024 * 1024
	nameForEverythingSmaller     = "everything smaller"
	proportionalSetSizeMetric    = "pss"
	residentSetSizeMetric        = "rss"
)

type ProcessMemory struct {
	Name         string `json:"name"`
	ProcessCount int    `json:"processCount"`
	MemoryBytes  uint64 `json:"memoryBytes"`
	Metric       string `json:"metric"`
}

func processMemory(procRoot string) ([]ProcessMemory, error) {
	entries, err := os.ReadDir(procRoot)
	if err != nil {
		return nil, err
	}

	measured := map[string]*ProcessMemory{}
	for _, entry := range entries {
		if _, notProcess := strconv.Atoi(entry.Name()); notProcess != nil {
			continue
		}
		directory := filepath.Join(procRoot, entry.Name())
		raw, err := os.ReadFile(filepath.Join(directory, "comm"))
		name := strings.TrimSpace(string(raw))
		if err != nil || name == "" {
			continue
		}
		bytes, metric := residentMemory(directory)
		if bytes == 0 {
			continue
		}
		if existing, seen := measured[name]; seen {
			existing.ProcessCount++
			existing.MemoryBytes += bytes
			continue
		}
		measured[name] = &ProcessMemory{Name: name, ProcessCount: 1, MemoryBytes: bytes, Metric: metric}
	}

	reported := make([]ProcessMemory, 0, len(measured))
	smaller := ProcessMemory{Name: nameForEverythingSmaller, Metric: proportionalSetSizeMetric}
	for _, process := range measured {
		if process.MemoryBytes >= smallestReportedProcessBytes {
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
	return reported, nil
}

func residentMemory(directory string) (uint64, string) {
	if raw, err := os.ReadFile(filepath.Join(directory, "smaps_rollup")); err == nil {
		for _, line := range strings.Split(string(raw), "\n") {
			if !strings.HasPrefix(line, "Pss:") {
				continue
			}
			fields := strings.Fields(line)
			if len(fields) < 2 {
				break
			}
			if kilobytes, err := strconv.ParseUint(fields[1], 10, 64); err == nil {
				return kilobytes * 1024, proportionalSetSizeMetric
			}
			break
		}
	}
	if raw, err := os.ReadFile(filepath.Join(directory, "statm")); err == nil {
		if fields := strings.Fields(string(raw)); len(fields) > 1 {
			if pages, err := strconv.ParseUint(fields[1], 10, 64); err == nil {
				return pages * uint64(os.Getpagesize()), residentSetSizeMetric
			}
		}
	}
	return 0, ""
}
