package main

import (
	"errors"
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

type fixedStorageProbe struct {
	usage StorageUsage
	err   error
}

func (probe fixedStorageProbe) Usage(string) (StorageUsage, error) {
	return probe.usage, probe.err
}

func TestTheSampleCarriesTheStorageTheNodeHasLeft(t *testing.T) {
	probe := NodeProbe{
		Proc:        ProcFilesystem{Root: "testdata/proc"},
		Storage:     fixedStorageProbe{usage: StorageUsage{Path: "/srv/testbed", TotalBytes: 900, FreeBytes: 300}},
		StoragePath: "/srv/testbed",
		Processes:   testProcessProbe(),
	}

	sample, err := probe.Sample("edge-1", "staging", time.Unix(0, 0))
	if err != nil {
		t.Fatalf("sampling failed: %v", err)
	}

	if sample.Storage.TotalBytes != 900 || sample.Storage.FreeBytes != 300 {
		t.Fatalf("expected the probed usage, got %+v", sample.Storage)
	}
}

func TestASampleIsRefusedRatherThanReportedWithoutStorage(t *testing.T) {
	probe := NodeProbe{
		Proc:        ProcFilesystem{Root: "testdata/proc"},
		Storage:     fixedStorageProbe{err: errors.New("no such filesystem")},
		StoragePath: "/srv/testbed",
		Processes:   testProcessProbe(),
	}

	if _, err := probe.Sample("edge-1", "staging", time.Unix(0, 0)); err == nil {
		t.Fatal("a sample with a zero storage field would read as a full disk, so it must be an error")
	}
}

func TestTheStoragePathFallsBackToTheDirectoryHoldingTheSpool(t *testing.T) {
	if path := storagePathOrSpoolDirectory("", "/srv/testbed/metrics.ndjson"); path != "/srv/testbed" {
		t.Fatalf("expected the spool directory, got %q", path)
	}
	if path := storagePathOrSpoolDirectory("/overlay", "/srv/testbed/metrics.ndjson"); path != "/overlay" {
		t.Fatalf("an explicit path must win, got %q", path)
	}
}

func testProcessProbe() ProcessProbe {
	return ProcessProbe{
		Root:                     "testdata/proc",
		SmallestReportedBytes:    1024 * 1024,
		NameForEverythingSmaller: "everything smaller",
		PageSizeBytes:            4096,
	}
}

func TestProcessMemoryIsGroupedByProgramName(t *testing.T) {
	processes, err := testProcessProbe().Usage()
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
}

func TestProcessesBelowTheThresholdAreSummedRatherThanDropped(t *testing.T) {
	processes, err := testProcessProbe().Usage()
	if err != nil {
		t.Fatalf("reading process memory failed: %v", err)
	}

	for _, process := range processes {
		if process.Name == "tiny" {
			t.Fatal("a process under the threshold must not be reported on its own")
		}
		if process.Name == "everything smaller" {
			if process.MemoryBytes != 64*4096 {
				t.Fatalf("the small ones have to be counted, not dropped, got %+v", process)
			}
			return
		}
	}
	t.Fatal("the entry summing the small processes is missing, so the parts would not add up")
}

func TestTheBiggestProcessComesFirst(t *testing.T) {
	processes, err := testProcessProbe().Usage()
	if err != nil {
		t.Fatalf("reading process memory failed: %v", err)
	}

	for index := 1; index < len(processes); index++ {
		if processes[index-1].MemoryBytes < processes[index].MemoryBytes {
			t.Fatalf("expected descending memory, got %+v", processes)
		}
	}
}

func TestGuestJiffiesAlreadyCountedInUserAreNotCountedAgain(t *testing.T) {
	busy, total, err := ProcFilesystem{Root: "testdata/guestproc"}.readCPUJiffies()
	if err != nil {
		t.Fatalf("readCPUJiffies returned an error: %v", err)
	}

	const expectedTotal = 100 + 20 + 30 + 400 + 5 + 0 + 1 + 0
	const expectedBusy = 100 + 20 + 30 + 0 + 1 + 0
	if total != expectedTotal || busy != expectedBusy {
		t.Errorf("jiffies = %d/%d, want %d/%d", busy, total, expectedBusy, expectedTotal)
	}
}

func TestAMissingMemAvailableIsAnErrorNotAFullNode(t *testing.T) {
	_, _, err := ProcFilesystem{Root: "testdata/nomemavailable"}.readMemoryBytes()
	if err == nil {
		t.Fatal("readMemoryBytes accepted a meminfo without MemAvailable")
	}
}

func TestTheFoldedBucketIsLabelledPssOnlyWhenEveryMemberIsPss(t *testing.T) {
	probe := ProcessProbe{NameForEverythingSmaller: "everything smaller", SmallestReportedBytes: 1 << 20}
	folded := probe.foldSmallOnesTogether(map[string]*ProcessMemory{
		"tiny-pss": {Name: "tiny-pss", ProcessCount: 1, MemoryBytes: 100, Metric: "pss"},
		"tiny-rss": {Name: "tiny-rss", ProcessCount: 1, MemoryBytes: 100, Metric: "rss"},
	})

	if len(folded) != 1 || folded[0].Metric != "rss" {
		t.Errorf("folded bucket = %+v, want one entry labelled rss", folded)
	}
}
