package main

import (
	"cmp"
	"fmt"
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
		Path       string `json:"path"`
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

func takeSample(root, storagePath, node string, now time.Time) (Sample, error) {
	sample := Sample{NodeName: node, ObservedAt: now.UTC()}
	stat, err := os.ReadFile(filepath.Join(root, "stat"))
	if err != nil {
		return sample, err
	}
	cpu := strings.Fields(strings.SplitN(string(stat), "\n", 2)[0])
	if len(cpu) < 9 || cpu[0] != "cpu" {
		return sample, fmt.Errorf("%s/stat has no aggregate cpu line", root)
	}
	var jiffies [8]uint64
	for i := range jiffies {
		if jiffies[i], err = strconv.ParseUint(cpu[i+1], 10, 64); err != nil {
			return sample, err
		}
		sample.CPUTotalJiffies += jiffies[i]
	}
	sample.CPUBusyJiffies = sample.CPUTotalJiffies - jiffies[3] - jiffies[4]

	meminfo, err := os.ReadFile(filepath.Join(root, "meminfo"))
	if err != nil {
		return sample, err
	}
	for _, line := range strings.Split(string(meminfo), "\n") {
		key, value, _ := strings.Cut(line, ":")
		fields := strings.Fields(value)
		if (key != "MemTotal" && key != "MemAvailable") || len(fields) == 0 {
			continue
		}
		kilobytes, err := strconv.ParseUint(fields[0], 10, 64)
		if err != nil {
			return sample, err
		}
		if key == "MemTotal" {
			sample.MemoryTotalBytes = kilobytes * 1024
		} else {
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
	blockSize := uint64(statfs.Bsize)
	sample.Storage.Path = storagePath
	sample.Storage.TotalBytes, sample.Storage.FreeBytes = statfs.Blocks*blockSize, statfs.Bavail*blockSize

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
			value, err := strconv.ParseUint(fields[i], 10, 64)
			if err != nil {
				return false, fmt.Errorf("interface line %q: %w", line, err)
			}
			n[i] = value
		}
		interfaces = append(interfaces, iface{strings.TrimSpace(name), n[0], n[1], n[3], n[8], n[9], n[11]})
		return true, nil
	})
	return interfaces, err
}

func processBytes(dir string) (uint64, string) {
	if raw, err := os.ReadFile(filepath.Join(dir, "smaps_rollup")); err == nil {
		for _, line := range strings.Split(string(raw), "\n") {
			if fields := strings.Fields(line); len(fields) > 1 && fields[0] == "Pss:" {
				if kilobytes, err := strconv.ParseUint(fields[1], 10, 64); err == nil {
					return kilobytes * 1024, "pss"
				}
			}
		}
	}
	if raw, err := os.ReadFile(filepath.Join(dir, "statm")); err == nil {
		if fields := strings.Fields(string(raw)); len(fields) > 1 {
			if pages, err := strconv.ParseUint(fields[1], 10, 64); err == nil {
				return pages * uint64(os.Getpagesize()), "rss"
			}
		}
	}
	return 0, ""
}

func readProcesses(root string) ([]processMemory, error) {
	entries, err := os.ReadDir(root)
	if err != nil {
		return nil, err
	}
	byName := map[string]*processMemory{}
	for _, entry := range entries {
		if _, err := strconv.Atoi(entry.Name()); err != nil {
			continue
		}
		dir := filepath.Join(root, entry.Name())
		raw, err := os.ReadFile(filepath.Join(dir, "comm"))
		name := strings.TrimSpace(string(raw))
		bytes, metric := processBytes(dir)
		if err != nil || name == "" || bytes == 0 {
			continue
		}
		if byName[name] == nil {
			byName[name] = &processMemory{Name: name, Metric: metric}
		}
		byName[name].ProcessCount++
		byName[name].MemoryBytes += bytes
	}

	processes := []processMemory{}
	smaller := processMemory{Name: "everything smaller", Metric: "pss"}
	for _, process := range byName {
		if process.MemoryBytes >= 1<<20 {
			processes = append(processes, *process)
			continue
		}
		smaller.ProcessCount += process.ProcessCount
		smaller.MemoryBytes += process.MemoryBytes
		if process.Metric == "rss" {
			smaller.Metric = "rss"
		}
	}
	if smaller.ProcessCount > 0 {
		processes = append(processes, smaller)
	}
	slices.SortFunc(processes, func(a, b processMemory) int { return cmp.Compare(b.MemoryBytes, a.MemoryBytes) })
	return processes, nil
}
