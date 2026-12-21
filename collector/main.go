package main

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	auxvClockTicks = 17
	wordBytes      = strconv.IntSize / 8
	timeLayout     = "2006-01-02T15:04:05.000Z"
)

var collectedProcessNames = map[string]bool{
	"edgecore":        true,
	"edgemesh-agent":  true,
	"containerd":      true,
	"containerd-shim": true,
}

type cpuCounters struct {
	Cores   int   `json:"cores"`
	ClkTck  int64 `json:"clk_tck"`
	User    int64 `json:"user"`
	Nice    int64 `json:"nice"`
	System  int64 `json:"system"`
	Idle    int64 `json:"idle"`
	IOWait  int64 `json:"iowait"`
	IRQ     int64 `json:"irq"`
	SoftIRQ int64 `json:"softirq"`
	Steal   int64 `json:"steal"`
}

type memory struct {
	TotalKB int64 `json:"total_kb"`
	AvailKB int64 `json:"avail_kb"`
}

type processCounters struct {
	UTime int64 `json:"utime"`
	STime int64 `json:"stime"`
	RSSKB int64 `json:"rss_kb"`
}

type process struct {
	Name  string `json:"name"`
	PID   int    `json:"pid"`
	Start int64  `json:"start"`
	processCounters
}

type diskCounters struct {
	Dev   string `json:"dev"`
	SectR int64  `json:"sect_r"`
	SectW int64  `json:"sect_w"`
}

type fileSystem struct {
	TotalB int64 `json:"total_b"`
	FreeB  int64 `json:"free_b"`
}

type fileSystems struct {
	Root fileSystem `json:"root"`
	Logs fileSystem `json:"logs"`
	Tmp  fileSystem `json:"tmp"`
}

type record struct {
	Run     string          `json:"run"`
	Node    string          `json:"node"`
	Seq     int64           `json:"seq"`
	TS      string          `json:"ts"`
	MonoMS  int64           `json:"mono_ms"`
	CPU     cpuCounters     `json:"cpu"`
	Mem     memory          `json:"mem"`
	Proc    []process       `json:"proc"`
	OOMKill int64           `json:"oom_kill"`
	Disk    diskCounters    `json:"disk"`
	FS      fileSystems     `json:"fs"`
	Self    processCounters `json:"self"`
}

type source struct {
	procDir  string
	diskName string
	rootPath string
	logsPath string
	tmpPath  string
}

func parseCPU(stat string) (cpuCounters, error) {
	var cpu cpuCounters
	found := false
	for _, line := range strings.Split(stat, "\n") {
		fields := strings.Fields(line)
		if len(fields) == 0 || !strings.HasPrefix(fields[0], "cpu") {
			continue
		}
		if fields[0] != "cpu" {
			cpu.Cores++
			continue
		}
		if len(fields) < 9 {
			return cpuCounters{}, fmt.Errorf("cpu line has %d fields, want at least 9", len(fields))
		}
		counters := []*int64{&cpu.User, &cpu.Nice, &cpu.System, &cpu.Idle, &cpu.IOWait, &cpu.IRQ, &cpu.SoftIRQ, &cpu.Steal}
		for i, counter := range counters {
			value, err := strconv.ParseInt(fields[i+1], 10, 64)
			if err != nil {
				return cpuCounters{}, err
			}
			*counter = value
		}
		found = true
	}
	if !found {
		return cpuCounters{}, errors.New("no cpu line")
	}
	return cpu, nil
}

func parseKeyedValue(content, key string) (int64, error) {
	for _, line := range strings.Split(content, "\n") {
		fields := strings.Fields(line)
		if len(fields) >= 2 && fields[0] == key {
			return strconv.ParseInt(fields[1], 10, 64)
		}
	}
	return 0, fmt.Errorf("no line starts with %q", key)
}

func parseProcessStat(stat string) (start, utime, stime int64, err error) {
	words := strings.Fields(stat[strings.LastIndexByte(stat, ')')+1:])
	if len(words) < 20 {
		return 0, 0, 0, fmt.Errorf("process stat has %d fields after the name, want at least 20", len(words))
	}
	if utime, err = strconv.ParseInt(words[11], 10, 64); err != nil {
		return 0, 0, 0, err
	}
	if stime, err = strconv.ParseInt(words[12], 10, 64); err != nil {
		return 0, 0, 0, err
	}
	if start, err = strconv.ParseInt(words[19], 10, 64); err != nil {
		return 0, 0, 0, err
	}
	return start, utime, stime, nil
}

func parseDisk(diskstats, name string) (diskCounters, error) {
	for _, line := range strings.Split(diskstats, "\n") {
		fields := strings.Fields(line)
		if len(fields) < 10 || fields[2] != name {
			continue
		}
		read, err := strconv.ParseInt(fields[5], 10, 64)
		if err != nil {
			return diskCounters{}, err
		}
		written, err := strconv.ParseInt(fields[9], 10, 64)
		if err != nil {
			return diskCounters{}, err
		}
		return diskCounters{Dev: name, SectR: read, SectW: written}, nil
	}
	return diskCounters{}, fmt.Errorf("no disk %q in diskstats", name)
}

func parseClockTicks(auxv []byte) (int64, error) {
	readWord := func(word []byte) uint64 {
		if wordBytes == 8 {
			return binary.NativeEndian.Uint64(word)
		}
		return uint64(binary.NativeEndian.Uint32(word))
	}
	for offset := 0; offset+2*wordBytes <= len(auxv); offset += 2 * wordBytes {
		if readWord(auxv[offset:]) == auxvClockTicks {
			return int64(readWord(auxv[offset+wordBytes:])), nil
		}
	}
	return 0, errors.New("no clock tick entry in auxv")
}

func readText(path ...string) (string, error) {
	content, err := os.ReadFile(filepath.Join(path...))
	return string(content), err
}

func readProcessCounters(processDir string) (start int64, counters processCounters, err error) {
	stat, err := readText(processDir, "stat")
	if err != nil {
		return 0, processCounters{}, err
	}
	if start, counters.UTime, counters.STime, err = parseProcessStat(stat); err != nil {
		return 0, processCounters{}, err
	}
	status, err := readText(processDir, "status")
	if err != nil {
		return 0, processCounters{}, err
	}
	if counters.RSSKB, err = parseKeyedValue(status, "VmRSS:"); err != nil {
		return 0, processCounters{}, err
	}
	return start, counters, nil
}

func readProcesses(procDir string, names map[string]bool) ([]process, error) {
	entries, err := os.ReadDir(procDir)
	if err != nil {
		return nil, err
	}
	processes := []process{}
	for _, entry := range entries {
		pid, err := strconv.Atoi(entry.Name())
		if err != nil {
			continue
		}
		processDir := filepath.Join(procDir, entry.Name())
		comm, err := readText(processDir, "comm")
		if err != nil {
			continue
		}
		name := strings.TrimSuffix(comm, "\n")
		if !names[name] {
			continue
		}
		start, counters, err := readProcessCounters(processDir)
		if err != nil {
			continue
		}
		processes = append(processes, process{Name: name, PID: pid, Start: start, processCounters: counters})
	}
	sort.Slice(processes, func(i, j int) bool { return processes[i].PID < processes[j].PID })
	return processes, nil
}

func readFileSystem(path string) (fileSystem, error) {
	var stat syscall.Statfs_t
	if err := syscall.Statfs(path, &stat); err != nil {
		return fileSystem{}, fmt.Errorf("statfs %s: %w", path, err)
	}
	blockBytes := int64(stat.Frsize)
	return fileSystem{TotalB: int64(stat.Blocks) * blockBytes, FreeB: int64(stat.Bfree) * blockBytes}, nil
}

func (s source) readCPU() (cpuCounters, error) {
	stat, err := readText(s.procDir, "stat")
	if err != nil {
		return cpuCounters{}, err
	}
	cpu, err := parseCPU(stat)
	if err != nil {
		return cpuCounters{}, err
	}
	auxv, err := os.ReadFile(filepath.Join(s.procDir, "self", "auxv"))
	if err != nil {
		return cpuCounters{}, err
	}
	cpu.ClkTck, err = parseClockTicks(auxv)
	return cpu, err
}

func (s source) readMemory() (memory, error) {
	meminfo, err := readText(s.procDir, "meminfo")
	if err != nil {
		return memory{}, err
	}
	var mem memory
	if mem.TotalKB, err = parseKeyedValue(meminfo, "MemTotal:"); err != nil {
		return memory{}, err
	}
	mem.AvailKB, err = parseKeyedValue(meminfo, "MemAvailable:")
	return mem, err
}

func (s source) readOOMKills() (int64, error) {
	vmstat, err := readText(s.procDir, "vmstat")
	if err != nil {
		return 0, err
	}
	return parseKeyedValue(vmstat, "oom_kill")
}

func (s source) readDisk() (diskCounters, error) {
	diskstats, err := readText(s.procDir, "diskstats")
	if err != nil {
		return diskCounters{}, err
	}
	return parseDisk(diskstats, s.diskName)
}

func (s source) readFileSystems() (fileSystems, error) {
	root, err := readFileSystem(s.rootPath)
	if err != nil {
		return fileSystems{}, err
	}
	logs, err := readFileSystem(s.logsPath)
	if err != nil {
		return fileSystems{}, err
	}
	tmp, err := readFileSystem(s.tmpPath)
	return fileSystems{Root: root, Logs: logs, Tmp: tmp}, err
}

func (s source) readRecord() (record, error) {
	var collected record
	var err error
	if collected.CPU, err = s.readCPU(); err != nil {
		return record{}, err
	}
	if collected.Mem, err = s.readMemory(); err != nil {
		return record{}, err
	}
	if collected.OOMKill, err = s.readOOMKills(); err != nil {
		return record{}, err
	}
	if collected.Proc, err = readProcesses(s.procDir, collectedProcessNames); err != nil {
		return record{}, err
	}
	if collected.Disk, err = s.readDisk(); err != nil {
		return record{}, err
	}
	if collected.FS, err = s.readFileSystems(); err != nil {
		return record{}, err
	}
	if _, collected.Self, err = readProcessCounters(filepath.Join(s.procDir, "self")); err != nil {
		return record{}, err
	}
	return collected, nil
}

func nextSlot(elapsed, interval time.Duration) int64 {
	return int64(elapsed/interval) + 1
}

func appendRecord(logFile *os.File, collected record) error {
	line, err := json.Marshal(collected)
	if err != nil {
		return err
	}
	_, err = logFile.Write(append(line, '\n'))
	return err
}

func (s source) collectUntilStopped(logFile *os.File, run, node string, interval time.Duration, stop <-chan os.Signal) error {
	started := time.Now()
	for seq := int64(0); ; seq++ {
		now := time.Now()
		collected, err := s.readRecord()
		if err != nil {
			return err
		}
		collected.Run, collected.Node, collected.Seq = run, node, seq
		collected.TS, collected.MonoMS = now.UTC().Format(timeLayout), now.Sub(started).Milliseconds()
		if err := appendRecord(logFile, collected); err != nil {
			return err
		}
		due := started.Add(time.Duration(nextSlot(time.Since(started), interval)) * interval)
		select {
		case <-stop:
			return nil
		case <-time.After(time.Until(due)):
		}
	}
}

func main() {
	log.SetFlags(0)
	if len(os.Args) == 5 && os.Args[1] == "read-client" {
		if err := readClientLog(os.Args[2], os.Args[3], os.Args[4], os.Stdout); err != nil {
			if errors.Is(err, errInvalidRange) {
				log.Print(err)
				os.Exit(3)
			}
			log.Fatal(err)
		}
		return
	}
	run := flag.String("run", "", "run id")
	diskName := flag.String("disk", "", "name of the whole disk in /proc/diskstats")
	rootPath := flag.String("root", "", "path on the root file system")
	logsPath := flag.String("logs", "", "directory for the collector log")
	tmpPath := flag.String("tmp", "", "path on the RAM-backed file system")
	interval := flag.Duration("interval", 5*time.Second, "time between two records")
	flag.Parse()
	if *run == "" || *diskName == "" || *rootPath == "" || *logsPath == "" || *tmpPath == "" || *interval <= 0 || flag.NArg() != 0 {
		flag.Usage()
		os.Exit(2)
	}
	node, err := os.Hostname()
	if err != nil {
		log.Fatal(err)
	}
	logPath := filepath.Join(*logsPath, fmt.Sprintf("collector-%s-%s.jsonl", *run, node))
	logFile, err := os.OpenFile(logPath, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		log.Fatal(err)
	}
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, syscall.SIGINT)
	procSource := source{procDir: "/proc", diskName: *diskName, rootPath: *rootPath, logsPath: *logsPath, tmpPath: *tmpPath}
	if err := procSource.collectUntilStopped(logFile, *run, node, *interval, stop); err != nil {
		log.Fatal(err)
	}
}
