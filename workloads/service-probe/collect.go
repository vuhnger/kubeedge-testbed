package main

import (
	"cmp"
	"context"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type Sample struct {
	NodeName             string    `json:"nodeName"`
	ObservedAt           time.Time `json:"observedAt"`
	CPUBusyJiffies       uint64    `json:"cpuBusyJiffies"`
	CPUTotalJiffies      uint64    `json:"cpuTotalJiffies"`
	MemoryTotalBytes     uint64    `json:"memoryTotalBytes"`
	MemoryAvailableBytes uint64    `json:"memoryAvailableBytes"`
	Storage              struct {
		TotalBytes uint64 `json:"totalBytes"`
		FreeBytes  uint64 `json:"freeBytes"`
	} `json:"storage"`
	Processes  []processMemory `json:"processes"`
	Interfaces []iface         `json:"interfaces"`
}

type processMemory struct {
	Name         string `json:"name"`
	ProcessCount int    `json:"processCount"`
	MemoryBytes  uint64 `json:"memoryBytes"`
	Metric       string `json:"metric"`
}

type iface struct {
	Name            string `json:"name"`
	ReceivedBytes   uint64 `json:"receivedBytes"`
	ReceivedPackets uint64 `json:"receivedPackets"`
	ReceivedDrops   uint64 `json:"receivedDrops"`
	SentBytes       uint64 `json:"sentBytes"`
	SentPackets     uint64 `json:"sentPackets"`
	SentDrops       uint64 `json:"sentDrops"`
}

func runCollect(ctx context.Context, logger *slog.Logger, node string) error {
	spool, err := openSpool(collectSpoolPath)
	if err != nil {
		return err
	}
	defer func() { _ = spool.Close() }()
	every(ctx, 5*time.Second, func() {
		sample, err := takeSample(procRoot, spoolDir, node, time.Now())
		if err == nil {
			err = appendRecord(spool, sample)
		}
		if err != nil {
			logger.Error("collecting a sample failed", "error", err)
		}
	})
	return nil
}

func takeSample(root, storagePath, node string, now time.Time) (Sample, error) {
	sample := Sample{NodeName: node, ObservedAt: now.UTC()}
	stat, err := os.ReadFile(filepath.Join(root, "stat"))
	if err != nil {
		return sample, err
	}
	var j [8]uint64
	if _, err := fmt.Sscanf(strings.SplitN(string(stat), "\n", 2)[0], "cpu %d %d %d %d %d %d %d %d", &j[0], &j[1], &j[2], &j[3], &j[4], &j[5], &j[6], &j[7]); err != nil {
		return sample, fmt.Errorf("%s/stat has no aggregate cpu line: %w", root, err)
	}
	for _, value := range j {
		sample.CPUTotalJiffies += value
	}
	sample.CPUBusyJiffies = sample.CPUTotalJiffies - j[3] - j[4]
	meminfo, err := os.ReadFile(filepath.Join(root, "meminfo"))
	if err != nil {
		return sample, err
	}
	for _, line := range strings.Split(string(meminfo), "\n") {
		var kilobytes uint64
		if _, err := fmt.Sscanf(line, "MemTotal: %d", &kilobytes); err == nil {
			sample.MemoryTotalBytes = kilobytes * 1024
		} else if _, err := fmt.Sscanf(line, "MemAvailable: %d", &kilobytes); err == nil {
			sample.MemoryAvailableBytes = kilobytes * 1024
		}
	}
	if sample.MemoryTotalBytes == 0 || sample.MemoryAvailableBytes == 0 {
		return sample, fmt.Errorf("%s/meminfo lacks MemTotal or MemAvailable", root)
	}
	var statfs syscall.Statfs_t
	if err := syscall.Statfs(storagePath, &statfs); err != nil {
		return sample, fmt.Errorf("statfs on %s: %w", storagePath, err)
	}
	sample.Storage.TotalBytes, sample.Storage.FreeBytes = statfs.Blocks*uint64(statfs.Bsize), statfs.Bavail*uint64(statfs.Bsize)
	if sample.Interfaces, err = readInterfaces(filepath.Join(root, "net/dev")); err != nil {
		return sample, err
	}
	sample.Processes, err = readProcesses(root)
	return sample, err
}

func readInterfaces(path string) ([]iface, error) {
	interfaces := []iface{}
	err := scanLines(path, func(line string) (bool, error) {
		name, counters, ok := strings.Cut(line, ":")
		fields := strings.Fields(counters)
		if !ok || len(fields) < 16 {
			return true, nil
		}
		var n [16]uint64
		for i := range n {
			var err error
			if n[i], err = strconv.ParseUint(fields[i], 10, 64); err != nil {
				return false, fmt.Errorf("interface line %q: %w", line, err)
			}
		}
		interfaces = append(interfaces, iface{strings.TrimSpace(name), n[0], n[1], n[3], n[8], n[9], n[11]})
		return true, nil
	})
	return interfaces, err
}

func readProcesses(root string) ([]processMemory, error) {
	entries, err := os.ReadDir(root)
	if err != nil {
		return nil, err
	}
	byName := map[string]*processMemory{}
	for _, entry := range entries {
		dir := filepath.Join(root, entry.Name())
		comm, _ := os.ReadFile(filepath.Join(dir, "comm"))
		statm, _ := os.ReadFile(filepath.Join(dir, "statm"))
		var size, pages uint64
		name := strings.TrimSpace(string(comm))
		if _, err := fmt.Sscan(string(statm), &size, &pages); err != nil || name == "" || !entry.IsDir() || pages == 0 {
			continue
		}
		if byName[name] == nil {
			byName[name] = &processMemory{Name: name, Metric: "rss"}
		}
		byName[name].ProcessCount++
		byName[name].MemoryBytes += pages * uint64(os.Getpagesize())
	}
	processes := []processMemory{}
	smaller := processMemory{Name: "everything smaller", Metric: "rss"}
	for _, process := range byName {
		if process.MemoryBytes >= 1<<20 {
			processes = append(processes, *process)
			continue
		}
		smaller.ProcessCount += process.ProcessCount
		smaller.MemoryBytes += process.MemoryBytes
	}
	if smaller.ProcessCount > 0 {
		processes = append(processes, smaller)
	}
	slices.SortFunc(processes, func(a, b processMemory) int { return cmp.Compare(b.MemoryBytes, a.MemoryBytes) })
	return processes, nil
}
