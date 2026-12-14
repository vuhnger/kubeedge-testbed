package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	kubeconfigPath              = "/etc/rancher/k3s/k3s.yaml"
	collectorLogDir             = "/root/measure"
	edgeCoreLogPath             = "/root/measure/edgecore.log"
	edgeCoreLoggingFlag         = "/root/measure/edgecore-logging"
	edgeCoreLoggingStopping     = "/root/measure/edgecore-logging-stopping"
	edgeCoreConnectedLine       = "Websocket connect to cloud access successful"
	edgeCoreConnectLimit        = 120
	edgeCoreLoggingHeldExitCode = 3
	collectorInitPath           = "collector.init"
	loadQueryPath               = "load.sql"
	collectorSource             = "../collector"
	repoRootFromController      = ".."
	listEdgeNodesPath           = `{range .items[*]}{.metadata.name} {.status.addresses[?(@.type=="InternalIP")].address}{"\n"}{end}`
)

const installCollectorScript = `set -eu
if [ -x /etc/init.d/soak ]; then
	/etc/init.d/soak disable
	/etc/init.d/soak stop
fi
cat > /usr/bin/collector.new
chmod 755 /usr/bin/collector.new
mv /usr/bin/collector.new /usr/bin/collector
sha256sum /usr/bin/collector | cut -d' ' -f1`

const installInitScript = `set -eu
cat > /etc/init.d/collector
chmod 755 /etc/init.d/collector`

const checkNeutralStateScript = `if ls /root/measure/collector-*.jsonl > /dev/null 2>&1; then
	echo "finish the earlier run first, /root/measure still has a collector log" >&2
	exit 1
fi`

const stopCollectorScript = `set -eu
/etc/init.d/collector stop
while pidof collector > /dev/null; do sleep 1; done`

var turnOnEdgeCoreLoggingScript = fmt.Sprintf(`set -eu
if [ -e %[1]s ] || [ -e %[5]s ]; then
	echo "another run has EdgeCore logging on, finish it first" >&2
	exit %[6]d
fi
touch %[1]s
: > %[2]s
/etc/init.d/edgecore restart
waited=0
until grep -q %[3]s %[2]s; do
	if [ "${waited}" -ge %[4]d ]; then
		echo "EdgeCore did not reconnect to CloudCore within %[4]d s" >&2
		exit 1
	fi
	sleep 1
	waited=$((waited + 1))
done`, quoteShell(edgeCoreLoggingFlag), quoteShell(edgeCoreLogPath), quoteShell(edgeCoreConnectedLine), edgeCoreConnectLimit,
	quoteShell(edgeCoreLoggingStopping), edgeCoreLoggingHeldExitCode)

var turnOffEdgeCoreLoggingScript = fmt.Sprintf(`set -eu
if [ -e %[1]s ]; then
	mv %[1]s %[3]s
fi
if [ -e %[3]s ]; then
	/etc/init.d/edgecore restart
	rm -f %[2]s %[3]s
fi`, quoteShell(edgeCoreLoggingFlag), quoteShell(edgeCoreLogPath), quoteShell(edgeCoreLoggingStopping))

var namePattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]*$`)

type edgeNode struct {
	name    string
	address string
}

type remoteShell func(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error

func runOverSSH(node edgeNode, script string, stdin io.Reader, stdout io.Writer) error {
	command := exec.Command("ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
		"-o", "ConnectTimeout=10", "root@"+node.address, script)
	command.Stdin, command.Stdout, command.Stderr = stdin, stdout, os.Stderr
	if err := command.Run(); err != nil {
		return fmt.Errorf("%s: %w", node.name, err)
	}
	return nil
}

func captureOutput(shell remoteShell, node edgeNode, script string, stdin io.Reader) (string, error) {
	var output bytes.Buffer
	err := shell(node, script, stdin, &output)
	return strings.TrimSpace(output.String()), err
}

func quoteShell(text string) string {
	return "'" + strings.ReplaceAll(text, "'", `'\''`) + "'"
}

func quoteSQL(text string) string {
	return "'" + strings.ReplaceAll(text, "'", "''") + "'"
}

func parseEdgeNodes(listing string) ([]edgeNode, error) {
	var nodes []edgeNode
	for _, line := range strings.Split(strings.TrimSpace(listing), "\n") {
		fields := strings.Fields(line)
		if len(fields) != 2 {
			return nil, fmt.Errorf("edge node line %q does not hold a name and an address", line)
		}
		nodes = append(nodes, edgeNode{name: fields[0], address: fields[1]})
	}
	return nodes, nil
}

func listEdgeNodes() ([]edgeNode, error) {
	command := exec.Command("kubectl", "get", "nodes", "--selector", "node-role.kubernetes.io/edge",
		"--output", "jsonpath="+listEdgeNodesPath)
	command.Env = append(os.Environ(), "KUBECONFIG="+kubeconfigPath)
	command.Stderr = os.Stderr
	listing, err := command.Output()
	if err != nil {
		return nil, fmt.Errorf("list the edge nodes: %w", err)
	}
	return parseEdgeNodes(string(listing))
}

func buildCollector() ([]byte, error) {
	buildDir, err := os.MkdirTemp("", "collector")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(buildDir)
	binaryPath := filepath.Join(buildDir, "collector")
	command := exec.Command("go", "build", "-C", collectorSource, "-trimpath", "-ldflags", "-s -w", "-o", binaryPath, ".")
	command.Env = append(os.Environ(), "CGO_ENABLED=0", "GOOS=linux", "GOARCH=amd64")
	command.Stdout, command.Stderr = os.Stderr, os.Stderr
	if err := command.Run(); err != nil {
		return nil, fmt.Errorf("build the collector: %w", err)
	}
	return os.ReadFile(binaryPath)
}

func installCollectors(shell remoteShell, nodes []edgeNode, binary, initScript []byte) error {
	checksum := sha256.Sum256(binary)
	for _, node := range nodes {
		installed, err := captureOutput(shell, node, installCollectorScript, bytes.NewReader(binary))
		if err != nil {
			return err
		}
		if installed != hex.EncodeToString(checksum[:]) {
			return fmt.Errorf("%s: the installed collector has checksum %q, want %x", node.name, installed, checksum)
		}
		if err := shell(node, installInitScript, bytes.NewReader(initScript), os.Stderr); err != nil {
			return err
		}
	}
	return nil
}

func collectorLogName(run string, node edgeNode) string {
	return fmt.Sprintf("collector-%s-%s.jsonl", run, node.name)
}

func remoteCollectorLog(run string, node edgeNode) string {
	return collectorLogDir + "/" + collectorLogName(run, node)
}

func edgeCoreLogCopy(runDir, run string, node edgeNode) string {
	return filepath.Join(runDir, fmt.Sprintf("edgecore-%s-%s.log", run, node.name))
}

func isCopied(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

func edgeCoreOffsetPath(runDir string, node edgeNode) string {
	return filepath.Join(runDir, "edgecore-offset-"+node.name)
}

func edgeCoreLoggingOffPath(runDir string, node edgeNode) string {
	return filepath.Join(runDir, "edgecore-logging-off-"+node.name)
}

func checkRunCanStart(shell remoteShell, nodes []edgeNode, runDir, run string) error {
	collected, err := filepath.Glob(filepath.Join(runDir, "collector-*.jsonl"))
	if err != nil {
		return err
	}
	if len(collected) > 0 {
		return fmt.Errorf("run %s is already collected in %s", run, runDir)
	}
	for _, node := range nodes {
		if err := shell(node, checkNeutralStateScript, nil, os.Stderr); err != nil {
			return err
		}
	}
	return nil
}

func startRun(shell remoteShell, nodes []edgeNode, runDir, run string, waitForStart func()) error {
	if err := checkRunCanStart(shell, nodes, runDir, run); err != nil {
		return err
	}
	for turnedOn, node := range nodes {
		if err := shell(node, turnOnEdgeCoreLoggingScript, nil, os.Stderr); err != nil {
			if isHeldByAnotherRun(err) {
				return errors.Join(err, turnOffEdgeCoreLogging(shell, nodes[:turnedOn]))
			}
			return errors.Join(err, turnOffEdgeCoreLogging(shell, nodes[:turnedOn+1]))
		}
	}
	waitForStart()
	if err := startCollectors(shell, nodes, runDir, run); err != nil {
		return errors.Join(err, turnOffEdgeCoreLogging(shell, nodes))
	}
	return nil
}

func isHeldByAnotherRun(err error) bool {
	var exitErr *exec.ExitError
	return errors.As(err, &exitErr) && exitErr.ExitCode() == edgeCoreLoggingHeldExitCode
}

func turnOffEdgeCoreLogging(shell remoteShell, nodes []edgeNode) error {
	var failures []error
	for _, node := range nodes {
		failures = append(failures, shell(node, turnOffEdgeCoreLoggingScript, nil, os.Stderr))
	}
	return errors.Join(failures...)
}

func startCollectors(shell remoteShell, nodes []edgeNode, runDir, run string) error {
	if err := checkRunCanStart(shell, nodes, runDir, run); err != nil {
		return err
	}
	if err := os.MkdirAll(runDir, 0o755); err != nil {
		return err
	}
	for started, node := range nodes {
		if err := startCollector(shell, node, runDir, run); err != nil {
			return errors.Join(err, abortStart(shell, nodes[:started+1], runDir, run))
		}
	}
	return nil
}

func startCollector(shell remoteShell, node edgeNode, runDir, run string) error {
	offset, err := captureOutput(shell, node, fmt.Sprintf(`set -eu
wc -c < %s
/etc/init.d/collector start %s >&2
sleep 1
[ -s %s ] || { logread -e collector | tail -n 5 >&2; exit 1; }`, quoteShell(edgeCoreLogPath), quoteShell(run), quoteShell(remoteCollectorLog(run, node))), nil)
	if err != nil {
		return err
	}
	if _, err := strconv.ParseInt(offset, 10, 64); err != nil {
		return fmt.Errorf("%s: size of the EdgeCore log: %w", node.name, err)
	}
	return os.WriteFile(edgeCoreOffsetPath(runDir, node), []byte(offset+"\n"), 0o644)
}

func abortStart(shell remoteShell, nodes []edgeNode, runDir, run string) error {
	var failures []error
	for _, node := range nodes {
		removeLog := stopCollectorScript + "\nrm -f " + quoteShell(remoteCollectorLog(run, node))
		failures = append(failures, shell(node, removeLog, nil, os.Stderr))
		if err := os.Remove(edgeCoreOffsetPath(runDir, node)); err != nil && !errors.Is(err, fs.ErrNotExist) {
			failures = append(failures, err)
		}
	}
	return errors.Join(failures...)
}

func fetchRange(shell remoteShell, node edgeNode, remotePath string, offset int64, localPath string) error {
	if _, err := os.Stat(localPath); err == nil {
		return nil
	}
	remoteFile := quoteShell(remotePath)
	described, err := captureOutput(shell, node, fmt.Sprintf(`set -eu
size="$(wc -c < %[1]s)"
length="$((size - %[2]d))"
echo "${length}"
if [ "${length}" -gt 0 ]; then tail -c +%[3]d %[1]s | head -c "${length}"; fi | sha256sum | cut -d' ' -f1`, remoteFile, offset, offset+1), nil)
	if err != nil {
		return err
	}
	fields := strings.Fields(described)
	if len(fields) != 2 {
		return fmt.Errorf("%s: %s gave %q, want a length and a checksum", node.name, remotePath, described)
	}
	length, err := strconv.ParseInt(fields[0], 10, 64)
	if err != nil || length < 0 {
		return fmt.Errorf("%s: %s is shorter than the offset %d", node.name, remotePath, offset)
	}
	partialPath := localPath + ".partial"
	partial, err := os.Create(partialPath)
	if err != nil {
		return err
	}
	defer os.Remove(partialPath)
	defer partial.Close()
	checksum := sha256.New()
	if length > 0 {
		fetch := fmt.Sprintf("tail -c +%d %s | head -c %d", offset+1, remoteFile, length)
		if err := shell(node, fetch, nil, io.MultiWriter(partial, checksum)); err != nil {
			return err
		}
	}
	copied, err := partial.Seek(0, io.SeekCurrent)
	if err != nil {
		return err
	}
	if copied != length || hex.EncodeToString(checksum.Sum(nil)) != fields[1] {
		return fmt.Errorf("%s: the copy of %s differs from the node in size or checksum", node.name, remotePath)
	}
	if err := partial.Sync(); err != nil {
		return err
	}
	return os.Rename(partialPath, localPath)
}

func finishRun(shell remoteShell, nodes []edgeNode, runDir, run string) error {
	offsets := map[edgeNode]int64{}
	var unfinished []edgeNode
	for _, node := range nodes {
		offsetText, err := os.ReadFile(edgeCoreOffsetPath(runDir, node))
		if err != nil {
			return fmt.Errorf("run %s was not started on %s: %w", run, node.name, err)
		}
		if offsets[node], err = strconv.ParseInt(strings.TrimSpace(string(offsetText)), 10, 64); err != nil {
			return err
		}
		if !isCopied(filepath.Join(runDir, collectorLogName(run, node))) || !isCopied(edgeCoreLogCopy(runDir, run, node)) ||
			!isCopied(edgeCoreLoggingOffPath(runDir, node)) {
			unfinished = append(unfinished, node)
		}
	}
	for _, node := range unfinished {
		if err := shell(node, stopCollectorScript, nil, os.Stderr); err != nil {
			return err
		}
	}
	for _, node := range unfinished {
		remoteLog := remoteCollectorLog(run, node)
		if err := fetchRange(shell, node, remoteLog, 0, filepath.Join(runDir, collectorLogName(run, node))); err != nil {
			return err
		}
		if err := shell(node, "rm -f "+quoteShell(remoteLog), nil, os.Stderr); err != nil {
			return err
		}
		if err := fetchRange(shell, node, edgeCoreLogPath, offsets[node], edgeCoreLogCopy(runDir, run, node)); err != nil {
			return err
		}
		if err := shell(node, turnOffEdgeCoreLoggingScript, nil, os.Stderr); err != nil {
			return err
		}
		if err := os.WriteFile(edgeCoreLoggingOffPath(runDir, node), nil, 0o644); err != nil {
			return err
		}
	}
	return nil
}

func loadRun(databasePath, run, collectorFiles string, summary io.Writer) error {
	loadQuery, err := os.ReadFile(loadQueryPath)
	if err != nil {
		return err
	}
	variables := fmt.Sprintf("SET VARIABLE run = %s;\nSET VARIABLE collector_files = %s;\n", quoteSQL(run), quoteSQL(collectorFiles))
	command := exec.Command("duckdb", "-no-agent", "-bail", databasePath)
	command.Stdin = strings.NewReader(variables + string(loadQuery))
	command.Stdout, command.Stderr = summary, os.Stderr
	if err := command.Run(); err != nil {
		return fmt.Errorf("load run %s into %s: %w", run, databasePath, err)
	}
	return nil
}

func installOnEdgeNodes() error {
	nodes, err := listEdgeNodes()
	if err != nil {
		return err
	}
	initScript, err := os.ReadFile(collectorInitPath)
	if err != nil {
		return err
	}
	binary, err := buildCollector()
	if err != nil {
		return err
	}
	return installCollectors(runOverSSH, nodes, binary, initScript)
}

func runCommand(arguments []string) error {
	if len(arguments) == 1 && arguments[0] == "install" {
		return installOnEdgeNodes()
	}
	if len(arguments) == 2 && arguments[0] == "schedule" {
		return scheduleFromRepo(arguments[1])
	}
	if len(arguments) == 2 && arguments[0] == "follow" {
		return followCampaign(arguments[1])
	}
	if len(arguments) != 3 || (arguments[0] != "start" && arguments[0] != "finish") {
		return errors.New("usage: cloud/controller install | schedule <campaign file> | follow <campaign> | start <campaign> <run> | finish <campaign> <run>")
	}
	campaign, run := arguments[1], arguments[2]
	if !namePattern.MatchString(campaign) || !namePattern.MatchString(run) {
		return errors.New("a campaign and a run are named with letters, digits, - and _")
	}
	measureDir, err := measureDirectory()
	if err != nil {
		return err
	}
	campaignDir := filepath.Join(measureDir, campaign)
	runDir := filepath.Join(campaignDir, run)
	nodes, err := listEdgeNodes()
	if err != nil {
		return err
	}
	if arguments[0] == "start" {
		return startRun(runOverSSH, nodes, runDir, run, func() {})
	}
	return finishAndLoadRun(nodes, campaignDir, run)
}

func measureDirectory() (string, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, "measure"), nil
}

func pathFromRepoRoot(path string) string {
	if filepath.IsAbs(path) {
		return path
	}
	return filepath.Join(repoRootFromController, path)
}

func scheduleFromRepo(schedulePath string) error {
	measureDir, err := measureDirectory()
	if err != nil {
		return err
	}
	nodes, err := listEdgeNodes()
	if err != nil {
		return err
	}
	if err := checkRoutersAnswer(runOverSSH, nodes); err != nil {
		return fmt.Errorf("the cloud node cannot log in to every router on its own key: %w", err)
	}
	return scheduleCampaign(pathFromRepoRoot(schedulePath), measureDir, enableCampaignUnit)
}

func checkRoutersAnswer(shell remoteShell, nodes []edgeNode) error {
	var failures []error
	for _, node := range nodes {
		failures = append(failures, shell(node, "true", nil, os.Stderr))
	}
	return errors.Join(failures...)
}

func enableCampaignUnit(campaign string) error {
	command := exec.Command("systemctl", "enable", "--now", "controller-follow@"+campaign+".service")
	command.Stdout, command.Stderr = os.Stdout, os.Stderr
	return command.Run()
}

func followCampaign(campaign string) error {
	if !namePattern.MatchString(campaign) {
		return errors.New("a campaign is named with letters, digits, - and _")
	}
	measureDir, err := measureDirectory()
	if err != nil {
		return err
	}
	campaignDir := filepath.Join(measureDir, campaign)
	content, err := os.ReadFile(filepath.Join(campaignDir, "schedule.yaml"))
	if err != nil {
		return err
	}
	schedule, err := readSchedule(content)
	if err != nil {
		return err
	}
	steps := runSteps{
		start: func(run string, waitForStart func()) error {
			nodes, err := listEdgeNodes()
			if err != nil {
				return err
			}
			return startRun(runOverSSH, nodes, filepath.Join(campaignDir, run), run, waitForStart)
		},
		finish: func(run string) error {
			nodes, err := listEdgeNodes()
			if err != nil {
				return err
			}
			return finishAndLoadRun(nodes, campaignDir, run)
		},
		abort: func(run string) error {
			nodes, err := listEdgeNodes()
			if err != nil {
				return err
			}
			return errors.Join(abortStart(runOverSSH, nodes, filepath.Join(campaignDir, run), run), turnOffEdgeCoreLogging(runOverSSH, nodes))
		},
	}
	return follow(campaignDir, schedule, steps, time.Now, sleepUntilWallClock)
}

func sleepUntilWallClock(moment time.Time) {
	for remaining := time.Until(moment.Round(0)); remaining > 0; remaining = time.Until(moment.Round(0)) {
		time.Sleep(min(remaining, time.Minute))
	}
}

func finishAndLoadRun(nodes []edgeNode, campaignDir, run string) error {
	runDir := filepath.Join(campaignDir, run)
	if err := finishRun(runOverSSH, nodes, runDir, run); err != nil {
		return err
	}
	return loadRun(campaignDir+".duckdb", run, filepath.Join(runDir, "collector-"+run+"-*.jsonl"), os.Stdout)
}

func main() {
	log.SetFlags(0)
	if err := runCommand(os.Args[1:]); err != nil {
		log.Fatal(err)
	}
}
