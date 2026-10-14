package main

import (
	"encoding/json"
	"os"
	"slices"
	"testing"
	"time"
)

func TestSampleReadsCpuMemoryAndInterfaces(t *testing.T) {
	observedAt := time.Date(2026, time.August, 24, 12, 0, 0, 0, time.UTC)

	sample, err := takeSample("testdata/proc", t.TempDir(), "exp-edge-1", observedAt)
	if err != nil {
		t.Fatalf("takeSample returned an error: %v", err)
	}

	const expectedTotalJiffies = 100 + 20 + 30 + 400 + 5 + 0 + 1 + 0
	const expectedBusyJiffies = 100 + 20 + 30 + 0 + 1 + 0

	if sample.CPUTotalJiffies != expectedTotalJiffies {
		t.Errorf("CPUTotalJiffies = %d, want %d", sample.CPUTotalJiffies, expectedTotalJiffies)
	}
	if sample.CPUBusyJiffies != expectedBusyJiffies {
		t.Errorf("CPUBusyJiffies = %d, want %d", sample.CPUBusyJiffies, expectedBusyJiffies)
	}
	if sample.MemoryTotalBytes != 4028316*1024 {
		t.Errorf("MemoryTotalBytes = %d, want %d", sample.MemoryTotalBytes, 4028316*1024)
	}
	if sample.MemoryAvailBytes != 3500000*1024 {
		t.Errorf("MemoryAvailableBytes = %d, want %d", sample.MemoryAvailBytes, 3500000*1024)
	}
	if sample.NodeName != "exp-edge-1" {
		t.Errorf("NodeName = %q, want exp-edge-1", sample.NodeName)
	}
	if sample.Storage.TotalBytes == 0 {
		t.Errorf("storage was not measured: %+v", sample.Storage)
	}

	var ethernet InterfaceCounters
	for _, candidate := range sample.Interfaces {
		if candidate.Name == "eth0" {
			ethernet = candidate
		}
	}
	if ethernet.Name == "" {
		t.Fatalf("eth0 missing from %+v", sample.Interfaces)
	}
	if ethernet.ReceivedBytes != 5000000 || ethernet.SentBytes != 2500000 {
		t.Errorf("byte counters = %d/%d, want 5000000/2500000", ethernet.ReceivedBytes, ethernet.SentBytes)
	}
	if ethernet.ReceivedDrops != 7 || ethernet.SentDrops != 3 {
		t.Errorf("drop counters = %d/%d, want 7/3", ethernet.ReceivedDrops, ethernet.SentDrops)
	}
}

func TestSampleKeepsTheKeysTheIngestReads(t *testing.T) {
	sample, err := takeSample("testdata/proc", t.TempDir(), "exp-edge-1", time.Unix(0, 0))
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(sample)
	if err != nil {
		t.Fatal(err)
	}
	var decoded map[string]any
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatal(err)
	}

	got := sampleKeys(decoded, "")
	slices.Sort(got)
	got = slices.Compact(got)
	want := []string{
		".cpuBusyJiffies", ".cpuTotalJiffies", ".memoryAvailableBytes", ".memoryTotalBytes", ".nodeName", ".observedAt",
		".storage.path", ".storage.totalBytes", ".storage.freeBytes",
		".processes[].name", ".processes[].processCount", ".processes[].memoryBytes", ".processes[].metric",
		".interfaces[].name", ".interfaces[].receivedBytes", ".interfaces[].receivedPackets", ".interfaces[].receivedDrops",
		".interfaces[].sentBytes", ".interfaces[].sentPackets", ".interfaces[].sentDrops",
	}
	slices.Sort(want)
	if !slices.Equal(got, want) {
		t.Fatalf("the ingest reads these keys from the spool, so a changed set breaks it.\ngot  %v\nwant %v", got, want)
	}
}

func sampleKeys(value any, prefix string) []string {
	switch typed := value.(type) {
	case map[string]any:
		paths := make([]string, 0, len(typed))
		for key, child := range typed {
			paths = append(paths, sampleKeys(child, prefix+"."+key)...)
		}
		return paths
	case []any:
		paths := make([]string, 0, len(typed))
		for _, child := range typed {
			paths = append(paths, sampleKeys(child, prefix+"[]")...)
		}
		return paths
	}
	return []string{prefix}
}

func TestSampleFailsLoudlyWhenProcfsIsMissing(t *testing.T) {
	if _, err := takeSample("testdata/does-not-exist", t.TempDir(), "node", time.Now()); err == nil {
		t.Fatal("takeSample should fail when procfs is not mounted")
	}
}

func TestASampleIsRefusedRatherThanReportedWithoutStorage(t *testing.T) {
	if _, err := takeSample("testdata/proc", "testdata/does-not-exist", "edge-1", time.Unix(0, 0)); err == nil {
		t.Fatal("a sample with a zero storage field would read as a full disk, so it must be an error")
	}
}

func TestProcessMemoryIsGroupedFoldedAndOrderedByProgramName(t *testing.T) {
	processes, err := processMemory("testdata/proc")
	if err != nil {
		t.Fatalf("reading process memory failed: %v", err)
	}

	byName := map[string]ProcessMemory{}
	for _, process := range processes {
		byName[process.Name] = process
	}

	if byName["edgecore"].MemoryBytes != 716800*1024 {
		t.Fatalf("expected edgecore to report its Pss, got %+v", byName["edgecore"])
	}
	if byName["edgecore"].Metric != "pss" {
		t.Fatalf("smaps_rollup was readable, so the metric must say pss, got %q", byName["edgecore"].Metric)
	}
	if _, reportedAlone := byName["tiny"]; reportedAlone {
		t.Fatal("a process under the threshold must not be reported on its own")
	}
	smaller, folded := byName[nameForEverythingSmaller]
	if !folded {
		t.Fatal("the entry summing the small processes is missing, so the parts would not add up")
	}
	if smaller.MemoryBytes != uint64(8*os.Getpagesize()) {
		t.Fatalf("the small ones have to be counted, not dropped, got %+v", smaller)
	}
	if smaller.Metric != "rss" {
		t.Fatalf("a folded process was measured with rss, so the bucket must say rss, got %q", smaller.Metric)
	}

	for index := 1; index < len(processes); index++ {
		if processes[index-1].MemoryBytes < processes[index].MemoryBytes {
			t.Fatalf("expected descending memory, got %+v", processes)
		}
	}
}

func TestAMissingMemAvailableIsAnErrorNotAFullNode(t *testing.T) {
	if _, _, err := readMemoryBytes("testdata/nomemavailable"); err == nil {
		t.Fatal("readMemoryBytes accepted a meminfo without MemAvailable")
	}
}
