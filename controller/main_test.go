package main

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const documentedRecord = `{"run":"%s","node":"%s","seq":%d,"ts":"2026-12-03T10:15:42.003Z","mono_ms":60004,` +
	`"cpu":{"cores":4,"clk_tck":100,"user":81234,"nice":0,"system":40211,"idle":2203311,"iowait":1840,"irq":0,"softirq":3120,"steal":0},` +
	`"mem":{"total_kb":3960000,"avail_kb":3402112},` +
	`"proc":[{"name":"edgecore","pid":812,"start":1534,"utime":9120,"stime":3011,"rss_kb":61240},` +
	`{"name":"containerd-shim","pid":1544,"start":31022,"utime":22,"stime":9,"rss_kb":9876}],` +
	`"oom_kill":0,"disk":{"dev":"sda","sect_r":1811234,"sect_w":902211},` +
	`"fs":{"root":{"total_b":57000000000,"free_b":54100000000},"logs":{"total_b":1980000000,"free_b":1978100000}},` +
	`"self":{"utime":4,"stime":2,"rss_kb":3100}}` + "\n"

var edge1 = edgeNode{name: "edge-1", address: "192.0.2.11"}
var edge2 = edgeNode{name: "edge-2", address: "192.0.2.12"}

func runLocally(_ edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
	command := exec.Command("sh", "-c", script)
	command.Stdin, command.Stdout, command.Stderr = stdin, stdout, os.Stderr
	return command.Run()
}

func failOnUse(t *testing.T) remoteShell {
	return func(node edgeNode, script string, _ io.Reader, _ io.Writer) error {
		t.Errorf("unexpected command on %s: %s", node.name, script)
		return nil
	}
}

func writeFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func readFile(t *testing.T, path string) string {
	t.Helper()
	content, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(content)
}

func listDir(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	names := []string{}
	for _, entry := range entries {
		names = append(names, entry.Name())
	}
	return names
}

func queryDatabase(t *testing.T, databasePath, query string) string {
	t.Helper()
	output, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", databasePath, "-c", query).CombinedOutput()
	if err != nil {
		t.Fatalf("%s: %v\n%s", query, err, output)
	}
	return strings.TrimSpace(string(output))
}

func TestParseEdgeNodes(t *testing.T) {
	nodes, err := parseEdgeNodes("edge-1 192.0.2.11\nedge-2 192.0.2.12\n")
	if err != nil {
		t.Fatal(err)
	}
	if want := []edgeNode{edge1, edge2}; !reflect.DeepEqual(nodes, want) {
		t.Errorf("parseEdgeNodes = %v, want %v", nodes, want)
	}
	for _, listing := range []string{"", "edge-1\n", "edge-1 192.0.2.11 extra\n"} {
		if _, err := parseEdgeNodes(listing); err == nil {
			t.Errorf("parseEdgeNodes(%q) gave no error", listing)
		}
	}
}

func TestRunCommandRejectsUnsafeNamesAndUnknownCommands(t *testing.T) {
	rejected := [][]string{
		{},
		{"install", "extra"},
		{"start", "pilot"},
		{"collect", "pilot", "r001"},
		{"start", "../pilot", "r001"},
		{"start", "pilot", "r001; reboot"},
		{"finish", "pilot", "r 001"},
		{"finish", "", "r001"},
		{"finish", "pilot", "-r001"},
	}
	for _, arguments := range rejected {
		if err := runCommand(arguments); err == nil {
			t.Errorf("runCommand(%q) gave no error", arguments)
		}
	}
}

func TestFetchRangeCopiesTheWholeFile(t *testing.T) {
	dir := t.TempDir()
	remotePath := filepath.Join(dir, "node's log.jsonl")
	writeFile(t, remotePath, "0123456789\n")
	localPath := filepath.Join(dir, "copy.jsonl")
	if err := fetchRange(runLocally, edge1, remotePath, 0, localPath); err != nil {
		t.Fatal(err)
	}
	if got := readFile(t, localPath); got != "0123456789\n" {
		t.Errorf("copy = %q", got)
	}
}

func TestFetchRangeCopiesFromTheOffset(t *testing.T) {
	dir := t.TempDir()
	remotePath := filepath.Join(dir, "edgecore.log")
	writeFile(t, remotePath, "before the run\nduring the run\n")
	localPath := filepath.Join(dir, "copy.log")
	if err := fetchRange(runLocally, edge1, remotePath, int64(len("before the run\n")), localPath); err != nil {
		t.Fatal(err)
	}
	if got := readFile(t, localPath); got != "during the run\n" {
		t.Errorf("copy = %q", got)
	}
}

func TestFetchRangeCopiesNothingWhenTheOffsetIsTheEnd(t *testing.T) {
	dir := t.TempDir()
	remotePath := filepath.Join(dir, "edgecore.log")
	writeFile(t, remotePath, "before the run\n")
	localPath := filepath.Join(dir, "copy.log")
	if err := fetchRange(runLocally, edge1, remotePath, int64(len("before the run\n")), localPath); err != nil {
		t.Fatal(err)
	}
	if got := readFile(t, localPath); got != "" {
		t.Errorf("copy = %q", got)
	}
}

func TestFetchRangeRejectsACopyThatDiffersFromTheNode(t *testing.T) {
	alterations := map[string]func(string) string{
		"changed byte": func(string) string { return "printf 'during the ruN\\n'" },
		"cut short":    func(string) string { return "printf 'during'" },
	}
	for name, alter := range alterations {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			remotePath := filepath.Join(dir, "edgecore.log")
			writeFile(t, remotePath, "before the run\nduring the run\n")
			localPath := filepath.Join(dir, "copy.log")
			alterTheCopy := func(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
				if strings.HasPrefix(script, "tail") {
					script = alter(script)
				}
				return runLocally(node, script, stdin, stdout)
			}
			if err := fetchRange(alterTheCopy, edge1, remotePath, int64(len("before the run\n")), localPath); err == nil {
				t.Error("a copy that differs gave no error")
			}
			if names := listDir(t, dir); !reflect.DeepEqual(names, []string{"edgecore.log"}) {
				t.Errorf("the directory holds %v after a failed copy", names)
			}
		})
	}
}

func TestFetchRangeRejectsAFileShorterThanTheOffset(t *testing.T) {
	dir := t.TempDir()
	remotePath := filepath.Join(dir, "edgecore.log")
	writeFile(t, remotePath, "short\n")
	if err := fetchRange(runLocally, edge1, remotePath, 100, filepath.Join(dir, "copy.log")); err == nil {
		t.Error("an offset past the end gave no error")
	}
}

func TestFetchRangeRejectsAMissingFile(t *testing.T) {
	dir := t.TempDir()
	if err := fetchRange(runLocally, edge1, filepath.Join(dir, "absent.log"), 0, filepath.Join(dir, "copy.log")); err == nil {
		t.Error("a missing file gave no error")
	}
}

func TestFetchRangeKeepsAnEarlierCopy(t *testing.T) {
	localPath := filepath.Join(t.TempDir(), "copy.log")
	writeFile(t, localPath, "checked earlier\n")
	if err := fetchRange(failOnUse(t), edge1, "/root/measure/absent.jsonl", 0, localPath); err != nil {
		t.Fatal(err)
	}
	if got := readFile(t, localPath); got != "checked earlier\n" {
		t.Errorf("copy = %q", got)
	}
}

func TestInstallCollectorsSendsTheBinaryAndTheInitScript(t *testing.T) {
	binary, initScript := []byte("collector binary"), []byte("init script")
	received := map[string][]string{}
	acceptInstall := func(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
		sent, err := io.ReadAll(stdin)
		if err != nil {
			return err
		}
		received[node.name] = append(received[node.name], string(sent))
		if script == installCollectorScript {
			fmt.Fprintf(stdout, "%x\n", sha256.Sum256(sent))
		}
		return nil
	}
	if err := installCollectors(acceptInstall, []edgeNode{edge1, edge2}, binary, initScript); err != nil {
		t.Fatal(err)
	}
	want := map[string][]string{"edge-1": {"collector binary", "init script"}, "edge-2": {"collector binary", "init script"}}
	if !reflect.DeepEqual(received, want) {
		t.Errorf("the nodes received %v, want %v", received, want)
	}
}

func TestInstallCollectorsRejectsAnotherChecksumOnTheNode(t *testing.T) {
	reportAnotherChecksum := func(_ edgeNode, script string, _ io.Reader, stdout io.Writer) error {
		if script != installCollectorScript {
			t.Errorf("unexpected command after a wrong checksum: %s", script)
		}
		fmt.Fprintf(stdout, "%x\n", sha256.Sum256([]byte("another binary")))
		return nil
	}
	if err := installCollectors(reportAnotherChecksum, []edgeNode{edge1}, []byte("collector binary"), nil); err == nil {
		t.Error("a wrong checksum gave no error")
	}
}

func TestStartCollectorsRecordsTheSizeOfEachEdgeCoreLog(t *testing.T) {
	runDir := filepath.Join(t.TempDir(), "pilot", "r001")
	sizes := map[string]string{"edge-1": "1234\n", "edge-2": "0\n"}
	started := []string{}
	startCollector := func(node edgeNode, script string, _ io.Reader, stdout io.Writer) error {
		if script == checkNeutralStateScript {
			return nil
		}
		if !strings.Contains(script, "/etc/init.d/collector start 'r001'") ||
			!strings.Contains(script, "'/root/measure/collector-r001-"+node.name+".jsonl'") {
			t.Errorf("start script on %s: %s", node.name, script)
		}
		started = append(started, node.name)
		io.WriteString(stdout, sizes[node.name])
		return nil
	}
	if err := startCollectors(startCollector, []edgeNode{edge1, edge2}, runDir, "r001"); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(started, []string{"edge-1", "edge-2"}) {
		t.Errorf("started on %v", started)
	}
	for node, size := range sizes {
		if got := readFile(t, filepath.Join(runDir, "edgecore-offset-"+node)); got != size {
			t.Errorf("offset of %s = %q, want %q", node, got, size)
		}
	}
}

func TestStartCollectorsStartsNoneWhenANodeHoldsAnEarlierLog(t *testing.T) {
	runDir := filepath.Join(t.TempDir(), "pilot", "r002")
	holdEarlierLogOnEdge2 := func(node edgeNode, script string, _ io.Reader, _ io.Writer) error {
		if script != checkNeutralStateScript {
			t.Errorf("unexpected command on %s: %s", node.name, script)
		}
		if node == edge2 {
			return errors.New("exit status 1")
		}
		return nil
	}
	if err := startCollectors(holdEarlierLogOnEdge2, []edgeNode{edge1, edge2}, runDir, "r002"); err == nil {
		t.Error("an earlier log on a node gave no error")
	}
	if _, err := os.Stat(runDir); !os.IsNotExist(err) {
		t.Errorf("the run directory exists after a refused start: %v", err)
	}
}

func TestStartCollectorsRefusesARunThatIsAlreadyCollected(t *testing.T) {
	runDir := t.TempDir()
	writeFile(t, filepath.Join(runDir, "collector-r001-edge-1.jsonl"), "{}\n")
	if err := startCollectors(failOnUse(t), []edgeNode{edge1}, runDir, "r001"); err == nil {
		t.Error("a collected run gave no error")
	}
}

func TestStartCollectorsFailsWhenTheCollectorDoesNotStart(t *testing.T) {
	runDir := filepath.Join(t.TempDir(), "r001")
	failToStart := func(_ edgeNode, script string, _ io.Reader, stdout io.Writer) error {
		if script == checkNeutralStateScript {
			return nil
		}
		io.WriteString(stdout, "1234\n")
		return errors.New("exit status 1")
	}
	if err := startCollectors(failToStart, []edgeNode{edge1}, runDir, "r001"); err == nil {
		t.Error("a collector that does not start gave no error")
	}
	if names := listDir(t, runDir); len(names) != 0 {
		t.Errorf("the run directory holds %v after a failed start", names)
	}
}

func TestFinishRunCopiesTheLogsAndRemovesTheCollectorLogFromTheNode(t *testing.T) {
	nodeDir, runDir := t.TempDir(), t.TempDir()
	collectorLog := filepath.Join(nodeDir, "collector-r001-edge-1.jsonl")
	writeFile(t, collectorLog, fmt.Sprintf(documentedRecord, "r001", "edge-1", 0))
	writeFile(t, filepath.Join(nodeDir, "edgecore.log"), "before the run\nduring the run\n")
	writeFile(t, edgeCoreOffsetPath(runDir, edge1), fmt.Sprintln(len("before the run\n")))
	stopped := 0
	runInNodeDir := func(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
		if script == stopCollectorScript {
			stopped++
			return nil
		}
		return runLocally(node, strings.ReplaceAll(script, collectorLogDir, nodeDir), stdin, stdout)
	}
	if err := finishRun(runInNodeDir, []edgeNode{edge1}, runDir, "r001"); err != nil {
		t.Fatal(err)
	}
	if stopped != 1 {
		t.Errorf("the collector was stopped %d times, want 1", stopped)
	}
	if err := finishRun(failOnUse(t), []edgeNode{edge1}, runDir, "r001"); err != nil {
		t.Fatalf("finishing a finished run again: %v", err)
	}
	if got := readFile(t, filepath.Join(runDir, "collector-r001-edge-1.jsonl")); got != fmt.Sprintf(documentedRecord, "r001", "edge-1", 0) {
		t.Errorf("collector log = %q", got)
	}
	if got := readFile(t, filepath.Join(runDir, "edgecore-r001-edge-1.log")); got != "during the run\n" {
		t.Errorf("EdgeCore log = %q", got)
	}
	if _, err := os.Stat(collectorLog); !os.IsNotExist(err) {
		t.Errorf("the collector log is still on the node: %v", err)
	}
	if got := readFile(t, filepath.Join(nodeDir, "edgecore.log")); got != "before the run\nduring the run\n" {
		t.Errorf("EdgeCore log on the node = %q", got)
	}
}

func TestFinishRunKeepsTheCollectorLogOnTheNodeWhenTheCopyFails(t *testing.T) {
	nodeDir, runDir := t.TempDir(), t.TempDir()
	collectorLog := filepath.Join(nodeDir, "collector-r001-edge-1.jsonl")
	writeFile(t, collectorLog, fmt.Sprintf(documentedRecord, "r001", "edge-1", 0))
	writeFile(t, edgeCoreOffsetPath(runDir, edge1), "0\n")
	cutTheCopy := func(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
		if script == stopCollectorScript {
			return nil
		}
		if strings.HasPrefix(script, "tail") {
			script = "printf cut"
		}
		return runLocally(node, strings.ReplaceAll(script, collectorLogDir, nodeDir), stdin, stdout)
	}
	if err := finishRun(cutTheCopy, []edgeNode{edge1}, runDir, "r001"); err == nil {
		t.Error("a cut copy gave no error")
	}
	if _, err := os.Stat(collectorLog); err != nil {
		t.Errorf("the collector log left the node after a failed copy: %v", err)
	}
}

func TestFinishRunStopsEveryCollectorBeforeItCopiesALog(t *testing.T) {
	runDir := t.TempDir()
	writeFile(t, edgeCoreOffsetPath(runDir, edge1), "0\n")
	writeFile(t, edgeCoreOffsetPath(runDir, edge2), "0\n")
	var commands []string
	recordCommands := func(node edgeNode, script string, _ io.Reader, _ io.Writer) error {
		if script == stopCollectorScript {
			commands = append(commands, "stop "+node.name)
			return nil
		}
		commands = append(commands, "copy "+node.name)
		return errors.New("exit status 1")
	}
	if err := finishRun(recordCommands, []edgeNode{edge1, edge2}, runDir, "r001"); err == nil {
		t.Error("a failed copy gave no error")
	}
	if want := []string{"stop edge-1", "stop edge-2", "copy edge-1"}; !reflect.DeepEqual(commands, want) {
		t.Errorf("commands = %v, want %v", commands, want)
	}
}

func TestStartCollectorsStopsTheStartedCollectorsWhenALaterOneFails(t *testing.T) {
	runDir := filepath.Join(t.TempDir(), "r001")
	var commands []string
	failOnEdge2 := func(node edgeNode, script string, _ io.Reader, stdout io.Writer) error {
		switch {
		case script == checkNeutralStateScript:
			return nil
		case strings.HasPrefix(script, stopCollectorScript):
			if !strings.HasSuffix(script, "rm -f '/root/measure/collector-r001-"+node.name+".jsonl'") {
				t.Errorf("abort script on %s: %s", node.name, script)
			}
			commands = append(commands, "abort "+node.name)
			return nil
		case node == edge2:
			commands = append(commands, "fail "+node.name)
			return errors.New("exit status 1")
		}
		commands = append(commands, "start "+node.name)
		io.WriteString(stdout, "1234\n")
		return nil
	}
	if err := startCollectors(failOnEdge2, []edgeNode{edge1, edge2}, runDir, "r001"); err == nil {
		t.Error("a collector that does not start gave no error")
	}
	if want := []string{"start edge-1", "fail edge-2", "abort edge-1", "abort edge-2"}; !reflect.DeepEqual(commands, want) {
		t.Errorf("commands = %v, want %v", commands, want)
	}
	if names := listDir(t, runDir); len(names) != 0 {
		t.Errorf("the run directory holds %v after a failed start", names)
	}
}

func TestStartCollectorsTurnsOnEdgeCoreLoggingBeforeTheCollector(t *testing.T) {
	runDir := filepath.Join(t.TempDir(), "r001")
	var steps []string
	recordSteps := func(node edgeNode, script string, _ io.Reader, stdout io.Writer) error {
		switch {
		case script == checkNeutralStateScript:
			steps = append(steps, "check "+node.name)
		case strings.Contains(script, "touch '/root/measure/edgecore-logging'") &&
			strings.Contains(script, ": > '/root/measure/edgecore.log'") &&
			strings.Contains(script, "/etc/init.d/edgecore restart") &&
			strings.Contains(script, "Websocket connect to cloud access successful"):
			steps = append(steps, "logging on "+node.name)
		case strings.Contains(script, "/etc/init.d/collector start 'r001'"):
			steps = append(steps, "collector "+node.name)
			io.WriteString(stdout, "1234\n")
		default:
			steps = append(steps, "other "+node.name)
		}
		return nil
	}
	waitForStart := func() { steps = append(steps, "start time") }
	if err := startRun(recordSteps, []edgeNode{edge1, edge2}, runDir, "r001", waitForStart); err != nil {
		t.Fatal(err)
	}
	want := []string{"check edge-1", "check edge-2", "logging on edge-1", "logging on edge-2", "start time",
		"check edge-1", "check edge-2", "collector edge-1", "collector edge-2"}
	if !reflect.DeepEqual(steps, want) {
		t.Errorf("start does not turn on EdgeCore logging before the collector: steps = %v, want %v", steps, want)
	}
}

func TestFinishRunRefusesARunThatWasNotStarted(t *testing.T) {
	if err := finishRun(failOnUse(t), []edgeNode{edge1}, t.TempDir(), "r001"); err == nil {
		t.Error("a run without a start gave no error")
	}
}

func TestLoadRunSetsTheColumnTypesAndReplacesARunThatIsLoadedAgain(t *testing.T) {
	dir := t.TempDir()
	databasePath := filepath.Join(dir, "pilot.duckdb")
	writeFile(t, filepath.Join(dir, "r001", "collector-r001-edge-1.jsonl"),
		fmt.Sprintf(documentedRecord, "r001", "edge-1", 0)+fmt.Sprintf(documentedRecord, "r001", "edge-1", 1))
	writeFile(t, filepath.Join(dir, "r001", "collector-r001-edge-2.jsonl"), fmt.Sprintf(documentedRecord, "r001", "edge-2", 0))
	writeFile(t, filepath.Join(dir, "r002", "collector-r002-edge-1.jsonl"), fmt.Sprintf(documentedRecord, "r002", "edge-1", 0))
	var summary bytes.Buffer
	for _, run := range []string{"r001", "r002", "r001"} {
		if err := loadRun(databasePath, run, filepath.Join(dir, run, "collector-"+run+"-*.jsonl"), &summary); err != nil {
			t.Fatal(err)
		}
	}
	if !strings.Contains(summary.String(), "edge-2") {
		t.Errorf("the summary does not name edge-2:\n%s", summary.String())
	}
	counts := queryDatabase(t, databasePath, "SELECT run, node, count(*) FROM collector GROUP BY ALL ORDER BY ALL")
	if want := "r001,edge-1,2\nr001,edge-2,1\nr002,edge-1,1"; counts != want {
		t.Errorf("records per run and node =\n%s, want\n%s", counts, want)
	}
	types := queryDatabase(t, databasePath, `SELECT typeof(ts), typeof(seq), typeof(mono_ms), typeof(cpu.cores), typeof(cpu."user"),
		typeof(mem.avail_kb), typeof(proc[1].pid), typeof(proc[1].utime), typeof(oom_kill), typeof(disk.sect_w),
		typeof(fs.root.free_b), typeof(self.rss_kb) FROM collector LIMIT 1`)
	if want := "TIMESTAMP_MS,BIGINT,BIGINT,INTEGER,BIGINT,BIGINT,INTEGER,BIGINT,BIGINT,BIGINT,BIGINT,BIGINT"; types != want {
		t.Errorf("column types = %s, want %s", types, want)
	}
	values := queryDatabase(t, databasePath, `SELECT ts::VARCHAR, cpu.idle, len(proc), proc[2].name, proc[2].rss_kb, disk.dev,
		fs.logs.total_b, self.utime FROM collector WHERE run = 'r002'`)
	if want := "2026-12-03 10:15:42.003,2203311,2,containerd-shim,9876,sda,1980000000,4"; values != want {
		t.Errorf("values = %s, want %s", values, want)
	}
}

func TestLoadRunFailsWithoutCollectorLogs(t *testing.T) {
	dir := t.TempDir()
	if err := loadRun(filepath.Join(dir, "pilot.duckdb"), "r001", filepath.Join(dir, "collector-r001-*.jsonl"), io.Discard); err == nil {
		t.Error("a run without collector logs gave no error")
	}
}

func TestLoadRunFailsOnALineThatIsNotARecord(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "collector-r001-edge-1.jsonl"), `{"run":"r001","seq":"not a number"}`+"\n")
	if err := loadRun(filepath.Join(dir, "pilot.duckdb"), "r001", filepath.Join(dir, "collector-r001-*.jsonl"), io.Discard); err == nil {
		t.Error("a line with a wrong type gave no error")
	}
}

func TestFinishRunTurnsOffEdgeCoreLoggingAfterTheCopy(t *testing.T) {
	nodeDir, runDir := t.TempDir(), t.TempDir()
	writeFile(t, filepath.Join(nodeDir, "collector-r001-edge-1.jsonl"), fmt.Sprintf(documentedRecord, "r001", "edge-1", 0))
	writeFile(t, filepath.Join(nodeDir, "edgecore.log"), "reconnected\nduring the run\n")
	writeFile(t, filepath.Join(nodeDir, "edgecore-logging"), "")
	writeFile(t, edgeCoreOffsetPath(runDir, edge1), fmt.Sprintln(len("reconnected\n")))
	restarts := 0
	runInNodeDir := func(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
		if script == stopCollectorScript {
			return nil
		}
		if strings.Contains(script, "/etc/init.d/edgecore restart") {
			if _, err := os.Stat(filepath.Join(runDir, "edgecore-r001-edge-1.log")); err != nil {
				t.Errorf("EdgeCore restarted before its log was copied: %v", err)
			}
			restarts++
			script = strings.ReplaceAll(script, "/etc/init.d/edgecore restart", ":")
		}
		return runLocally(node, strings.ReplaceAll(script, collectorLogDir, nodeDir), stdin, stdout)
	}
	if err := finishRun(runInNodeDir, []edgeNode{edge1}, runDir, "r001"); err != nil {
		t.Fatal(err)
	}
	_, flagErr := os.Stat(filepath.Join(nodeDir, "edgecore-logging"))
	_, logErr := os.Stat(filepath.Join(nodeDir, "edgecore.log"))
	if restarts != 1 || !os.IsNotExist(flagErr) || !os.IsNotExist(logErr) {
		t.Errorf("finish does not turn off EdgeCore logging after the copy: %d restarts, flag %v, log %v", restarts, flagErr, logErr)
	}
	if got := readFile(t, filepath.Join(runDir, "edgecore-r001-edge-1.log")); got != "during the run\n" {
		t.Errorf("EdgeCore log = %q", got)
	}
	if err := finishRun(failOnUse(t), []edgeNode{edge1}, runDir, "r001"); err != nil {
		t.Fatalf("finishing a finished run again: %v", err)
	}
}

func TestAbortStartTurnsOffEdgeCoreLogging(t *testing.T) {
	runDir := filepath.Join(t.TempDir(), "r001")
	var loggingOff []string
	failCollectorOnEdge2 := func(node edgeNode, script string, _ io.Reader, stdout io.Writer) error {
		switch {
		case script == turnOffEdgeCoreLoggingScript:
			loggingOff = append(loggingOff, node.name)
		case strings.Contains(script, "/etc/init.d/collector start") && node == edge2:
			return errors.New("exit status 1")
		case strings.Contains(script, "/etc/init.d/collector start"):
			io.WriteString(stdout, "1234\n")
		}
		return nil
	}
	if err := startRun(failCollectorOnEdge2, []edgeNode{edge1, edge2}, runDir, "r001", func() {}); err == nil {
		t.Error("a collector that does not start gave no error")
	}
	if want := []string{"edge-1", "edge-2"}; !reflect.DeepEqual(loggingOff, want) {
		t.Errorf("a failed start leaves EdgeCore logging on: logging turned off on %v, want %v", loggingOff, want)
	}
}

const standInEdgeCoreRestart = `{
	if [ -e /root/measure/edgecore-logging ]; then echo flag; else echo no flag; fi
	cat /root/measure/edgecore.log
} > /root/measure/at-restart
if [ -e /root/measure/edgecore-logging ]; then
	echo 'I1214 10:08:07.088142 3076 websocket.go:93] Websocket connect to cloud access successful' >> /root/measure/edgecore.log
fi`

func runOnStandInRouter(t *testing.T, nodeDir, script, restart string) error {
	t.Helper()
	script = strings.ReplaceAll(script, "/etc/init.d/edgecore restart", restart)
	script = strings.ReplaceAll(script, "sleep 1", ":")
	return runLocally(edge1, strings.ReplaceAll(script, collectorLogDir, nodeDir), nil, io.Discard)
}

func TestTurnOnEdgeCoreLoggingRestartsWithTheFlagOnAnEmptyLog(t *testing.T) {
	nodeDir := t.TempDir()
	writeFile(t, filepath.Join(nodeDir, "edgecore.log"), "earlier run\n")
	err := runOnStandInRouter(t, nodeDir, turnOnEdgeCoreLoggingScript, standInEdgeCoreRestart)
	atRestart, _ := os.ReadFile(filepath.Join(nodeDir, "at-restart"))
	if err != nil || string(atRestart) != "flag\n" {
		t.Errorf("turn-on restarted EdgeCore without the logging flag or onto the earlier log: error %v, at restart %q", err, atRestart)
	}
	if err := runOnStandInRouter(t, t.TempDir(), turnOnEdgeCoreLoggingScript, ":"); err == nil {
		t.Error("turn-on succeeded although EdgeCore never logged its reconnection line")
	}
}

func TestTurnOffEdgeCoreLoggingRetriesAFailedRestart(t *testing.T) {
	nodeDir := t.TempDir()
	writeFile(t, filepath.Join(nodeDir, "edgecore-logging"), "")
	writeFile(t, filepath.Join(nodeDir, "edgecore.log"), "during the run\n")
	if err := runOnStandInRouter(t, nodeDir, turnOffEdgeCoreLoggingScript, "false"); err == nil {
		t.Error("a failed EdgeCore restart gave no error")
	}
	if err := runOnStandInRouter(t, nodeDir, turnOffEdgeCoreLoggingScript, standInEdgeCoreRestart); err != nil {
		t.Fatal(err)
	}
	atRestart, _ := os.ReadFile(filepath.Join(nodeDir, "at-restart"))
	_, logErr := os.Stat(filepath.Join(nodeDir, "edgecore.log"))
	if string(atRestart) != "no flag\nduring the run\n" || !os.IsNotExist(logErr) {
		t.Errorf("turn-off did not restart EdgeCore without the flag after a failed restart: at restart %q, log %v", atRestart, logErr)
	}
}

func TestTurnOnEdgeCoreLoggingRefusesARouterThatLogsForAnotherRun(t *testing.T) {
	nodeDir := t.TempDir()
	writeFile(t, filepath.Join(nodeDir, "edgecore-logging"), "")
	writeFile(t, filepath.Join(nodeDir, "edgecore.log"), "another run\n")
	err := runOnStandInRouter(t, nodeDir, turnOnEdgeCoreLoggingScript, standInEdgeCoreRestart)
	var exitErr *exec.ExitError
	if !errors.As(err, &exitErr) || exitErr.ExitCode() != edgeCoreLoggingHeldExitCode {
		t.Errorf("turn-on on a router that logs for another run gave %v, want exit code %d", err, edgeCoreLoggingHeldExitCode)
	}
	if got := readFile(t, filepath.Join(nodeDir, "edgecore.log")); got != "another run\n" {
		t.Errorf("turn-on changed the other run's EdgeCore log to %q", got)
	}
	if _, err := os.Stat(filepath.Join(nodeDir, "at-restart")); err == nil {
		t.Error("turn-on restarted EdgeCore under the other run")
	}
}

func TestStartRunLeavesLoggingOnForTheRunThatHoldsARouter(t *testing.T) {
	heldByAnotherRun := exec.Command("sh", "-c", fmt.Sprintf("exit %d", edgeCoreLoggingHeldExitCode)).Run()
	var loggingOff []string
	edge2IsHeld := func(node edgeNode, script string, _ io.Reader, _ io.Writer) error {
		switch {
		case script == turnOffEdgeCoreLoggingScript:
			loggingOff = append(loggingOff, node.name)
		case script == turnOnEdgeCoreLoggingScript && node == edge2:
			return fmt.Errorf("%s: %w", node.name, heldByAnotherRun)
		}
		return nil
	}
	if err := startRun(edge2IsHeld, []edgeNode{edge1, edge2}, filepath.Join(t.TempDir(), "r001"), "r001", func() {}); err == nil {
		t.Error("a start on a router that logs for another run gave no error")
	}
	if want := []string{"edge-1"}; !reflect.DeepEqual(loggingOff, want) {
		t.Errorf("logging turned off on %v, want %v", loggingOff, want)
	}
}

func TestCheckRoutersAnswerNamesTheRouterThatRefusesTheCloudNode(t *testing.T) {
	refuseEdge2 := func(node edgeNode, script string, _ io.Reader, _ io.Writer) error {
		if node == edge2 {
			return errors.New("edge-2: Permission denied (publickey)")
		}
		return nil
	}
	err := checkRoutersAnswer(refuseEdge2, []edgeNode{edge1, edge2})
	if err == nil || !strings.Contains(err.Error(), "edge-2") {
		t.Errorf("error = %v, want one that names edge-2", err)
	}
	if err := checkRoutersAnswer(refuseEdge2, []edgeNode{edge1}); err != nil {
		t.Errorf("a router that answers was refused: %v", err)
	}
}
