package main

import (
	"testing"
	"time"
)

func testFilesystem() ProcFilesystem {
	return ProcFilesystem{Root: "testdata/proc"}
}

func TestSampleReadsCpuMemoryAndInterfaces(t *testing.T) {
	observedAt := time.Date(2026, time.August, 24, 12, 0, 0, 0, time.UTC)

	sample, err := testFilesystem().Sample("exp-edge-1", "exp", observedAt)
	if err != nil {
		t.Fatalf("Sample returned an error: %v", err)
	}

	const expectedTotalJiffies = 100 + 20 + 30 + 400 + 5 + 0 + 1
	const expectedBusyJiffies = expectedTotalJiffies - 400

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
	if sample.NodeName != "exp-edge-1" || sample.Environment != "exp" {
		t.Errorf("node identity = %q/%q, want exp-edge-1/exp", sample.NodeName, sample.Environment)
	}
}

func TestInterfaceCountersIncludeDrops(t *testing.T) {
	sample, err := testFilesystem().Sample("exp-edge-1", "exp", time.Now())
	if err != nil {
		t.Fatalf("Sample returned an error: %v", err)
	}

	ethernet, found := interfaceNamed(sample.Interfaces, "eth0")
	if !found {
		t.Fatalf("eth0 missing from %+v", sample.Interfaces)
	}

	if ethernet.ReceivedBytes != 5000000 || ethernet.SentBytes != 2500000 {
		t.Errorf("byte counters = %d/%d, want 5000000/2500000", ethernet.ReceivedBytes, ethernet.SentBytes)
	}
	if ethernet.ReceivedDrops != 7 || ethernet.SentDrops != 3 {
		t.Errorf("drop counters = %d/%d, want 7/3", ethernet.ReceivedDrops, ethernet.SentDrops)
	}
}

func TestSampleFailsLoudlyWhenProcfsIsMissing(t *testing.T) {
	_, err := ProcFilesystem{Root: "testdata/does-not-exist"}.Sample("node", "exp", time.Now())
	if err == nil {
		t.Fatal("Sample should fail when procfs is not mounted")
	}
}

func interfaceNamed(counters []InterfaceCounters, name string) (InterfaceCounters, bool) {
	for _, candidate := range counters {
		if candidate.Name == name {
			return candidate, true
		}
	}
	return InterfaceCounters{}, false
}
