package routers_test

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
)

type router struct {
	root string
	name string
}

func newRouter(t *testing.T, name string) *router {
	t.Helper()
	r := &router{root: t.TempDir(), name: name}
	for file, contents := range map[string]string{
		"hostname": name + "\n",
		"boot_id":  "boot-1\n",
		"tcp":      "0: 0B000A0A:9352 0A000A0A:2710 01 00000000\n",
		"edgecore": `#!/bin/sh
echo restart >> restarts
echo "Websocket connect to cloud access successful" >> edgecore.log
`,
		"collector": `#!/bin/sh
if [ "$1" = start ]; then
 echo "recording $2" >> edgecore.log
 printf '{"run":"%s","node":"%s","seq":0,"ts":"2026-12-14T12:00:00.000Z","mono_ms":0}\n' "$2" "$(cat hostname)" > "collector-$2-$(cat hostname).jsonl"
fi`,
		"crictl": "#!/bin/sh\nexit 0",
		"pidof":  "#!/bin/sh\n[ \"$1\" = edgecore ]",
		"sleep":  "#!/bin/sh\nexit 0",
	} {
		if err := os.WriteFile(filepath.Join(r.root, file), []byte(contents), 0755); err != nil {
			t.Fatal(err)
		}
	}
	return r
}

func (r *router) Command(ctx context.Context, script string) (string, error) {
	script = strings.NewReplacer("/root/measure", ".", "/etc/init.d/", "./", "/proc/sys/kernel/random/", "./", "/proc/sys/kernel/", "./", "/proc/net/tcp", "./tcp", "/usr/bin/collector", "./collector", "/usr/bin/edgecore", "./edgecore").Replace(script)
	cmd := exec.CommandContext(ctx, "sh", "-c", script)
	cmd.Dir = r.root
	cmd.Env = append(os.Environ(), "PATH="+r.root+":"+os.Getenv("PATH"))
	output, err := cmd.CombinedOutput()
	if err != nil {
		return "", fmt.Errorf("%s: %w: %s", script, err, output)
	}
	return strings.TrimSpace(string(output)), nil
}

func (r *router) CopyRange(ctx context.Context, path string, offset, length int64, w io.Writer) error {
	f, err := os.Open(filepath.Join(r.root, filepath.Base(path)))
	if err != nil {
		return err
	}
	defer func() { _ = f.Close() }()
	_, err = io.Copy(w, io.NewSectionReader(f, offset, length))
	return err
}

func TestCampaignCopiesEachRangeAndLoadsEachRunOnce(t *testing.T) {
	folder := t.TempDir()
	nodes := map[string]routers.Router{}
	for _, name := range []string{"edge-1", "edge-2", "edge-3"} {
		nodes[name] = newRouter(t, name)
	}
	spec := engine.Spec{Repetitions: 2, Record: []string{"edgecore", "resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
	lab := routers.NewLab(folder, "uid", spec.Record, nodes)
	runner := engine.Runner{Folder: folder, Lab: lab}
	status, err := runner.Run(t.Context(), spec)
	if err != nil || status.Valid != 2 || status.Phase != "Done" {
		t.Fatalf("%+v %v", status, err)
	}
	for name, node := range nodes {
		restarts, err := os.ReadFile(filepath.Join(node.(*router).root, "restarts"))
		if err != nil || string(restarts) != "restart\nrestart\n" {
			t.Fatalf("%s: %q %v", name, restarts, err)
		}
		for _, run := range []string{"uid-1", "uid-2"} {
			log, err := os.ReadFile(filepath.Join(folder, run, "edgecore-"+name+".log"))
			if err != nil || string(log) != "recording "+run+"\n" {
				t.Fatalf("%s %s: %q %v", name, run, log, err)
			}
		}
	}
	rows, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", filepath.Join(folder, "campaign.duckdb"), "select count(*), count(distinct run), count(distinct node) from collector").CombinedOutput()
	if err != nil || strings.TrimSpace(string(rows)) != "6,2,3" {
		t.Fatalf("%s %v", rows, err)
	}
}

type rebooting struct{ *router }

func (r rebooting) Command(ctx context.Context, script string) (string, error) {
	if strings.Contains(script, "collector stop") {
		if err := os.WriteFile(filepath.Join(r.root, "boot_id"), []byte("boot-2"), 0600); err != nil {
			return "", err
		}
	}
	return r.router.Command(ctx, script)
}
func TestRebootMakesTheRunInvalidButKeepsTheLog(t *testing.T) {
	folder := t.TempDir()
	spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
	nodes := map[string]routers.Router{"edge-1": rebooting{newRouter(t, "edge-1")}}
	runner := engine.Runner{Folder: folder, Lab: routers.NewLab(folder, "uid", spec.Record, nodes)}
	status, err := runner.Run(t.Context(), spec)
	if err != nil || status.Invalid != 1 || !strings.Contains(status.Cause, "boot") {
		t.Fatalf("%+v %v", status, err)
	}
	if _, err := os.Stat(filepath.Join(folder, "uid-1", "collector-uid-1-edge-1.jsonl")); err != nil {
		t.Fatal(err)
	}
}

func TestTruncatedCollectorFileIsInvalidEvenWithMatchingChecksum(t *testing.T) {
	folder := t.TempDir()
	spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
	node := newRouter(t, "edge-1")
	nodes := map[string]routers.Router{"edge-1": node}
	runner := engine.Runner{Folder: folder, Lab: routers.NewLab(folder, "uid", spec.Record, nodes), Report: func(status engine.Status) {
		if status.Phase == "Measuring" {
			if err := os.WriteFile(filepath.Join(node.root, "collector-uid-1-edge-1.jsonl"), []byte("{\"run\":\"uid-1\",\"seq\":1}\n"), 0600); err != nil {
				t.Fatal(err)
			}
		}
	}}
	status, err := runner.Run(t.Context(), spec)
	if err != nil || status.Invalid != 1 || status.Valid != 0 || !strings.Contains(status.Cause, "sample") {
		t.Fatalf("%+v %v", status, err)
	}
}

func TestFailedStartDoesNotWaitForeverForAMissingCollectorLog(t *testing.T) {
	node := newRouter(t, "edge-1")
	if err := os.WriteFile(filepath.Join(node.root, "collector"), []byte("#!/bin/sh\nexit 1\n"), 0755); err != nil {
		t.Fatal(err)
	}
	folder := t.TempDir()
	spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
	lab := routers.NewLab(folder, "uid", spec.Record, map[string]routers.Router{"edge-1": node})
	status, err := (engine.Runner{Folder: folder, Lab: lab}).Run(t.Context(), spec)
	if err != nil || status.Phase != "Done" || status.Invalid != 1 {
		t.Fatalf("%+v %v", status, err)
	}
}
