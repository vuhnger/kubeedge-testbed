package main

import (
	"encoding/binary"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

const procStat = `cpu  81234 0 40211 2203311 1840 0 3120 0 7 9
cpu0 20000 0 10000 550000 400 0 800 0 0 0
cpu1 20000 0 10000 550000 400 0 800 0 0 0
cpu2 20000 0 10000 550000 400 0 800 0 0 0
cpu3 21234 0 10211 553311 640 0 720 0 0 0
intr 12345 0 0
ctxt 99
`

const procMeminfo = `MemTotal:        3960000 kB
MemFree:         3000000 kB
MemAvailable:    3402112 kB
`

const procDiskstats = `   8       0 sda 5000 10 1811234 300 7000 20 902211 400 0 500 700
   8       1 sda1 4000 10 1800000 300 6000 20 900000 400 0 500 700
`

const edgecoreStat = "812 (edgecore) S 1 812 812 0 -1 4194560 100 0 0 0 9120 3011 0 0 20 0 17 0 1534 123456 15310 18446744073709551615\n"

func writeFiles(t *testing.T, dir string, files map[string]string) {
	t.Helper()
	for name, content := range files {
		path := filepath.Join(dir, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

func buildAuxv(entries ...uint64) string {
	var auxv []byte
	for _, entry := range entries {
		if wordBytes == 8 {
			auxv = binary.NativeEndian.AppendUint64(auxv, entry)
		} else {
			auxv = binary.NativeEndian.AppendUint32(auxv, uint32(entry))
		}
	}
	return string(auxv)
}

func buildProcDir(t *testing.T) string {
	t.Helper()
	procDir := t.TempDir()
	writeFiles(t, procDir, map[string]string{
		"stat":        procStat,
		"meminfo":     procMeminfo,
		"vmstat":      "nr_free_pages 5\noom_kill 3\n",
		"diskstats":   procDiskstats,
		"self/auxv":   buildAuxv(6, 4096, auxvClockTicks, 100, 0, 0),
		"self/stat":   "77 (collector) S 1 77 77 0 -1 0 0 0 0 0 4 2 0 0 20 0 5 0 40000 1000 775 0\n",
		"self/status": "Name:\tcollector\nVmRSS:\t    3100 kB\n",
		"812/comm":    "edgecore\n",
		"812/stat":    edgecoreStat,
		"812/status":  "Name:\tedgecore\nVmPeak:\t  900000 kB\nVmRSS:\t   61240 kB\n",
		"1544/comm":   "containerd-shim\n",
		"1544/stat":   "1544 (containerd-shim) S 1 1544 1544 0 -1 0 0 0 0 0 22 9 0 0 20 0 11 0 31022 1000 2469 0\n",
		"1544/status": "VmRSS:\t    9876 kB\n",
		"99/comm":     "web\n",
		"99/stat":     "99 (web) S 1 99 99 0 -1 0 0 0 0 0 1 1 0 0 20 0 5 0 50000 1000 100 0\n",
		"99/status":   "VmRSS:\t    5000 kB\n",
		"2000/comm":   "containerd\n",
		"3000/comm":   "edgemesh-agent\n",
		"3000/stat":   "3000 (edgemesh-agent) S 1 3000\n",
		"3000/status": "VmRSS:\t    1 kB\n",
		"irq/comm":    "edgecore\n",
	})
	return procDir
}

func TestParseCPU(t *testing.T) {
	t.Run("total line", func(t *testing.T) {
		cpu, err := parseCPU(procStat)
		if err != nil {
			t.Fatal(err)
		}
		want := cpuCounters{Cores: 4, User: 81234, System: 40211, Idle: 2203311, IOWait: 1840, SoftIRQ: 3120}
		if cpu != want {
			t.Errorf("parseCPU = %+v, want %+v", cpu, want)
		}
	})
	t.Run("missing total", func(t *testing.T) {
		for _, stat := range []string{"", "cpu0 1 2 3 4 5 6 7 8\n", "cpu 1 2 3\n", "cpu a 2 3 4 5 6 7 8\n"} {
			if _, err := parseCPU(stat); err == nil {
				t.Errorf("parseCPU(%q) gave no error", stat)
			}
		}
	})
}

func TestParseKeyedValue(t *testing.T) {
	cases := []struct {
		content, key string
		want         int64
	}{
		{procMeminfo, "MemTotal:", 3960000},
		{procMeminfo, "MemAvailable:", 3402112},
		{"nr_free_pages 5\noom_kill 3\n", "oom_kill", 3},
		{"Name:\tedgecore\nVmRSS:\t   61240 kB\n", "VmRSS:", 61240},
	}
	for _, c := range cases {
		got, err := parseKeyedValue(c.content, c.key)
		if err != nil || got != c.want {
			t.Errorf("parseKeyedValue(%q) = %d, %v, want %d", c.key, got, err, c.want)
		}
	}
	if _, err := parseKeyedValue(procMeminfo, "MemAvail:"); err == nil {
		t.Error("a missing key gave no error")
	}
}

func TestParseProcessStat(t *testing.T) {
	stat := "4242 (a b) c) R 1 4242 4242 0 -1 0 0 0 0 0 150 25 0 0 20 0 1 0 987654 1000 10 0\n"
	start, utime, stime, err := parseProcessStat(stat)
	if err != nil {
		t.Fatal(err)
	}
	if start != 987654 || utime != 150 || stime != 25 {
		t.Errorf("start, utime, stime = %d, %d, %d, want 987654, 150, 25", start, utime, stime)
	}
	if _, _, _, err := parseProcessStat("4242 (cut) R 1 2 3\n"); err == nil {
		t.Error("a cut stat line gave no error")
	}
}

func TestParseDisk(t *testing.T) {
	disk, err := parseDisk(procDiskstats, "sda")
	if err != nil {
		t.Fatal(err)
	}
	want := diskCounters{Dev: "sda", SectR: 1811234, SectW: 902211}
	if disk != want {
		t.Errorf("parseDisk = %+v, want %+v", disk, want)
	}
	if _, err := parseDisk(procDiskstats, "sdb"); err == nil {
		t.Error("a missing disk gave no error")
	}
}

func TestParseClockTicks(t *testing.T) {
	ticks, err := parseClockTicks([]byte(buildAuxv(6, 4096, auxvClockTicks, 100, 0, 0)))
	if err != nil || ticks != 100 {
		t.Errorf("parseClockTicks = %d, %v, want 100", ticks, err)
	}
	if _, err := parseClockTicks([]byte(buildAuxv(6, 4096, 0, 0))); err == nil {
		t.Error("auxv without the entry gave no error")
	}
}

func TestSource_ReadRecord(t *testing.T) {
	t.Run("processes", func(t *testing.T) {
		procDir := buildProcDir(t)
		got, err := source{procDir: procDir, diskName: "sda", rootPath: procDir, logsPath: procDir, tmpPath: procDir}.readRecord()
		if err != nil {
			t.Fatal(err)
		}
		if got.FS.Root.TotalB <= 0 || got.FS.Root.FreeB <= 0 || got.FS.Root.FreeB > got.FS.Root.TotalB || got.FS.Logs != got.FS.Root || got.FS.Tmp != got.FS.Root {
			t.Errorf("file systems = %+v", got.FS)
		}
		got.FS = fileSystems{}
		want := record{
			CPU: cpuCounters{Cores: 4, ClkTck: 100, User: 81234, System: 40211, Idle: 2203311, IOWait: 1840, SoftIRQ: 3120},
			Mem: memory{TotalKB: 3960000, AvailKB: 3402112},
			Proc: []process{
				{Name: "edgecore", PID: 812, Start: 1534, processCounters: processCounters{UTime: 9120, STime: 3011, RSSKB: 61240}},
				{Name: "containerd-shim", PID: 1544, Start: 31022, processCounters: processCounters{UTime: 22, STime: 9, RSSKB: 9876}},
			},
			OOMKill: 3,
			Disk:    diskCounters{Dev: "sda", SectR: 1811234, SectW: 902211},
			Self:    processCounters{UTime: 4, STime: 2, RSSKB: 3100},
		}
		if !reflect.DeepEqual(got, want) {
			t.Errorf("readRecord =\n%+v, want\n%+v", got, want)
		}
	})
	t.Run("missing disk", func(t *testing.T) {
		procDir := buildProcDir(t)
		if _, err := (source{procDir: procDir, diskName: "nvme0n1", rootPath: procDir, logsPath: procDir, tmpPath: procDir}).readRecord(); err == nil {
			t.Error("a disk that is not in diskstats gave no error")
		}
	})
	t.Run("kernel", func(t *testing.T) {
		diskstats, err := os.ReadFile("/proc/diskstats")
		if err != nil {
			t.Fatal(err)
		}
		diskName := strings.Fields(string(diskstats))[2]
		got, err := source{procDir: "/proc", diskName: diskName, rootPath: "/", logsPath: t.TempDir(), tmpPath: os.TempDir()}.readRecord()
		if err != nil {
			t.Fatal(err)
		}
		if got.CPU.Cores < 1 || got.CPU.ClkTck != 100 || got.CPU.Idle <= 0 {
			t.Errorf("cpu = %+v", got.CPU)
		}
		if got.Mem.AvailKB <= 0 || got.Mem.AvailKB > got.Mem.TotalKB {
			t.Errorf("mem = %+v", got.Mem)
		}
		if got.Self.RSSKB <= 0 || got.FS.Root.TotalB <= 0 {
			t.Errorf("self = %+v, root = %+v", got.Self, got.FS.Root)
		}
	})
}

func TestRecordMarshal(t *testing.T) {
	documented := `{"run":"r017","node":"edge-2","seq":12,"ts":"2026-12-03T10:15:42.003Z","mono_ms":60004,` +
		`"cpu":{"cores":4,"clk_tck":100,"user":81234,"nice":0,"system":40211,"idle":2203311,"iowait":1840,"irq":0,"softirq":3120,"steal":0},` +
		`"mem":{"total_kb":3960000,"avail_kb":3402112},` +
		`"proc":[{"name":"edgecore","pid":812,"start":1534,"utime":9120,"stime":3011,"rss_kb":61240},` +
		`{"name":"containerd-shim","pid":1544,"start":31022,"utime":22,"stime":9,"rss_kb":9876}],` +
		`"oom_kill":0,"disk":{"dev":"sda","sect_r":1811234,"sect_w":902211},` +
		`"fs":{"root":{"total_b":57000000000,"free_b":54100000000},"logs":{"total_b":1980000000,"free_b":1978100000},"tmp":{"total_b":2056785920,"free_b":2056224768}},` +
		`"self":{"utime":4,"stime":2,"rss_kb":3100}}`
	collected := record{
		Run: "r017", Node: "edge-2", Seq: 12, MonoMS: 60004,
		TS:  time.Date(2026, 12, 3, 10, 15, 42, 3_900_000, time.UTC).Format(timeLayout),
		CPU: cpuCounters{Cores: 4, ClkTck: 100, User: 81234, System: 40211, Idle: 2203311, IOWait: 1840, SoftIRQ: 3120},
		Mem: memory{TotalKB: 3960000, AvailKB: 3402112},
		Proc: []process{
			{Name: "edgecore", PID: 812, Start: 1534, processCounters: processCounters{UTime: 9120, STime: 3011, RSSKB: 61240}},
			{Name: "containerd-shim", PID: 1544, Start: 31022, processCounters: processCounters{UTime: 22, STime: 9, RSSKB: 9876}},
		},
		Disk: diskCounters{Dev: "sda", SectR: 1811234, SectW: 902211},
		FS: fileSystems{
			Root: fileSystem{TotalB: 57000000000, FreeB: 54100000000},
			Logs: fileSystem{TotalB: 1980000000, FreeB: 1978100000},
			Tmp:  fileSystem{TotalB: 2056785920, FreeB: 2056224768},
		},
		Self: processCounters{UTime: 4, STime: 2, RSSKB: 3100},
	}
	line, err := json.Marshal(collected)
	if err != nil {
		t.Fatal(err)
	}
	if string(line) != documented {
		t.Errorf("record marshals as\n%s, want\n%s", line, documented)
	}
}

func TestReadProcesses(t *testing.T) {
	t.Run("no match", func(t *testing.T) {
		processes, err := readProcesses(buildProcDir(t), map[string]bool{"absent": true})
		if err != nil {
			t.Fatal(err)
		}
		line, err := json.Marshal(processes)
		if err != nil || string(line) != "[]" {
			t.Errorf("no match marshals as %s, %v, want []", line, err)
		}
	})
	t.Run("kernel", func(t *testing.T) {
		comm, err := os.ReadFile("/proc/self/comm")
		if err != nil {
			t.Fatal(err)
		}
		processes, err := readProcesses("/proc", map[string]bool{strings.TrimSuffix(string(comm), "\n"): true})
		if err != nil {
			t.Fatal(err)
		}
		for _, found := range processes {
			if found.PID == os.Getpid() && found.Start > 0 && found.RSSKB > 0 {
				return
			}
		}
		t.Errorf("the test process %d is not in %+v", os.Getpid(), processes)
	})
}

func TestNextSlot(t *testing.T) {
	interval := 5 * time.Second
	cases := map[time.Duration]int64{0: 1, 4900 * time.Millisecond: 1, 5 * time.Second: 2, 12 * time.Second: 3}
	for elapsed, want := range cases {
		if got := nextSlot(elapsed, interval); got != want {
			t.Errorf("nextSlot(%v) = %d, want %d", elapsed, got, want)
		}
	}
}
