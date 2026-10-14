package main

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type InterfaceCounters struct {
	Name            string `json:"name"`
	ReceivedBytes   uint64 `json:"receivedBytes"`
	ReceivedPackets uint64 `json:"receivedPackets"`
	ReceivedDrops   uint64 `json:"receivedDrops"`
	SentBytes       uint64 `json:"sentBytes"`
	SentPackets     uint64 `json:"sentPackets"`
	SentDrops       uint64 `json:"sentDrops"`
}

type Sample struct {
	NodeName         string              `json:"nodeName"`
	ObservedAt       time.Time           `json:"observedAt"`
	CPUBusyJiffies   uint64              `json:"cpuBusyJiffies"`
	CPUTotalJiffies  uint64              `json:"cpuTotalJiffies"`
	MemoryTotalBytes uint64              `json:"memoryTotalBytes"`
	MemoryAvailBytes uint64              `json:"memoryAvailableBytes"`
	Storage          StorageUsage        `json:"storage"`
	Processes        []ProcessMemory     `json:"processes"`
	Interfaces       []InterfaceCounters `json:"interfaces"`
}

func takeSample(procRoot string, storagePath string, nodeName string, now time.Time) (Sample, error) {
	busy, total, err := readCPUJiffies(procRoot)
	if err != nil {
		return Sample{}, fmt.Errorf("reading cpu jiffies: %w", err)
	}

	memoryTotal, memoryAvailable, err := readMemoryBytes(procRoot)
	if err != nil {
		return Sample{}, fmt.Errorf("reading memory: %w", err)
	}

	interfaces, err := readInterfaceCounters(procRoot)
	if err != nil {
		return Sample{}, fmt.Errorf("reading interface counters: %w", err)
	}

	storage, err := storageUsage(storagePath)
	if err != nil {
		return Sample{}, fmt.Errorf("reading storage: %w", err)
	}

	processes, err := processMemory(procRoot)
	if err != nil {
		return Sample{}, fmt.Errorf("reading process memory: %w", err)
	}

	return Sample{
		NodeName:         nodeName,
		ObservedAt:       now.UTC(),
		CPUBusyJiffies:   busy,
		CPUTotalJiffies:  total,
		MemoryTotalBytes: memoryTotal,
		MemoryAvailBytes: memoryAvailable,
		Storage:          storage,
		Processes:        processes,
		Interfaces:       interfaces,
	}, nil
}

func readCPUJiffies(procRoot string) (busy uint64, total uint64, err error) {
	file, err := os.Open(filepath.Join(procRoot, "stat"))
	if err != nil {
		return 0, 0, err
	}
	defer func() { _ = file.Close() }()

	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) < 5 || fields[0] != "cpu" {
			continue
		}
		const (
			idleFieldOffset            = 3
			iowaitFieldOffset          = 4
			guestFieldsCountedInUserAt = 8
		)
		for offset, field := range fields[1:] {
			if offset >= guestFieldsCountedInUserAt {
				break
			}
			value, parseErr := strconv.ParseUint(field, 10, 64)
			if parseErr != nil {
				return 0, 0, fmt.Errorf("parsing /proc/stat field %d: %w", offset, parseErr)
			}
			total += value
			if offset != idleFieldOffset && offset != iowaitFieldOffset {
				busy += value
			}
		}
		return busy, total, nil
	}
	if err := scanner.Err(); err != nil {
		return 0, 0, err
	}
	return 0, 0, fmt.Errorf("no aggregate cpu line in %s", filepath.Join(procRoot, "stat"))
}

func readMemoryBytes(procRoot string) (total uint64, available uint64, err error) {
	file, err := os.Open(filepath.Join(procRoot, "meminfo"))
	if err != nil {
		return 0, 0, err
	}
	defer func() { _ = file.Close() }()

	wanted := map[string]*uint64{"MemTotal:": &total, "MemAvailable:": &available}
	found := map[string]bool{}
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) < 2 {
			continue
		}
		target, isWanted := wanted[fields[0]]
		if !isWanted {
			continue
		}
		kilobytes, parseErr := strconv.ParseUint(fields[1], 10, 64)
		if parseErr != nil {
			return 0, 0, fmt.Errorf("parsing %s: %w", fields[0], parseErr)
		}
		*target = kilobytes * 1024
		found[fields[0]] = true
	}
	if err := scanner.Err(); err != nil {
		return 0, 0, err
	}
	for field := range wanted {
		if !found[field] {
			return 0, 0, fmt.Errorf("no %s in %s, so memory in use would silently read as the whole node", field, filepath.Join(procRoot, "meminfo"))
		}
	}
	return total, available, nil
}

func readInterfaceCounters(procRoot string) ([]InterfaceCounters, error) {
	file, err := os.Open(filepath.Join(procRoot, "net/dev"))
	if err != nil {
		return nil, err
	}
	defer func() { _ = file.Close() }()

	counters := make([]InterfaceCounters, 0, 8)
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		name, values, ok := parseInterfaceLine(scanner.Text())
		if !ok {
			continue
		}
		counters = append(counters, InterfaceCounters{
			Name:            name,
			ReceivedBytes:   values[0],
			ReceivedPackets: values[1],
			ReceivedDrops:   values[3],
			SentBytes:       values[8],
			SentPackets:     values[9],
			SentDrops:       values[11],
		})
	}
	if err := scanner.Err(); err != nil {
		return nil, err
	}
	return counters, nil
}

func parseInterfaceLine(line string) (name string, values [16]uint64, ok bool) {
	const expectedCounterCount = 16

	separator := strings.IndexByte(line, ':')
	if separator < 0 {
		return "", values, false
	}

	name = strings.TrimSpace(line[:separator])
	fields := strings.Fields(line[separator+1:])
	if name == "" || len(fields) < expectedCounterCount {
		return "", values, false
	}

	for index := 0; index < expectedCounterCount; index++ {
		value, err := strconv.ParseUint(fields[index], 10, 64)
		if err != nil {
			return "", values, false
		}
		values[index] = value
	}
	return name, values, true
}

type StorageUsage struct {
	Path       string `json:"path"`
	TotalBytes uint64 `json:"totalBytes"`
	FreeBytes  uint64 `json:"freeBytes"`
}

func storageUsage(path string) (StorageUsage, error) {
	var statistics syscall.Statfs_t
	if err := syscall.Statfs(path, &statistics); err != nil {
		return StorageUsage{}, fmt.Errorf("statfs on %s: %w", path, err)
	}

	blockSize := uint64(statistics.Bsize)
	return StorageUsage{
		Path:       path,
		TotalBytes: statistics.Blocks * blockSize,
		FreeBytes:  statistics.Bavail * blockSize,
	}, nil
}
