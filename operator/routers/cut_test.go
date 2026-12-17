package routers_test

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
)

func newCutRouter(t *testing.T, name string) *router {
	t.Helper()
	r := newRouter(t, name)
	for file, contents := range map[string]string{
		"nft": `#!/bin/sh
case "$*" in
"-f -") cat > nft-ruleset ;;
"list table inet testbed-cut") [ -f nft-ruleset ] ;;
"delete table inet testbed-cut") rm nft-ruleset ;;
*) exit 1 ;;
esac`,
		"ucode": `#!/bin/sh
n=$(($(cat ucode-calls 2>/dev/null || echo 0) + 1))
echo "$n" > ucode-calls
echo "179754761$n.00000000$n"`,
		"sleep": `#!/bin/sh
while [ ! -e release ]; do /bin/sleep 0.01; done
echo "$1" >> slept`,
	} {
		if err := os.WriteFile(filepath.Join(r.root, file), []byte(contents), 0755); err != nil {
			t.Fatal(err)
		}
	}
	return r
}

func release(t *testing.T, r *router) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(r.root, "release"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := os.Stat(filepath.Join(r.root, "nft-ruleset")); os.IsNotExist(err) {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("cut not restored")
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestCutAutoRestore(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	ruleset, err := os.ReadFile(filepath.Join(r.root, "nft-ruleset"))
	if err != nil {
		t.Fatal("cut installed no rules: ", err)
	}
	rules := string(ruleset)
	for _, order := range [][2]string{
		{"ip saddr 10.10.0.10 tcp dport 22 accept", "ip saddr 10.10.0.10 drop"},
		{"ip saddr 10.10.0.10 udp sport 123 accept", "ip saddr 10.10.0.10 drop"},
		{"ip daddr 10.10.0.10 tcp sport 22 accept", "ip daddr 10.10.0.10 drop"},
		{"ip daddr 10.10.0.10 udp dport 123 accept", "ip daddr 10.10.0.10 drop"},
	} {
		first, last := strings.Index(rules, order[0]), strings.LastIndex(rules, order[1])
		if first < 0 || last < 0 || first > last {
			t.Errorf("cut rules lack %q before %q:\n%s", order[0], order[1], rules)
		}
	}
	if !strings.Contains(rules, "hook forward") || strings.Contains(rules, "reject") {
		t.Errorf("cut rules must drop forwarded traffic and never reject:\n%s", rules)
	}
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err == nil {
		t.Error("cut twice for one run")
	}
	release(t, r)
	slept, err := os.ReadFile(filepath.Join(r.root, "slept"))
	if err != nil || strings.TrimSpace(string(slept)) != "2" {
		t.Fatalf("cut slept %q before restoring: %v", slept, err)
	}
	times, err := r.Command(t.Context(), "cuttimes uid-1")
	want := `{"run":"uid-1","node":"edge-1","cut":"1797547611.000000001","restored":"1797547612.000000002"}`
	if err != nil || times != want {
		t.Fatalf("cut times %q, want %q: %v", times, want, err)
	}
}

func TestReadyDuringCut(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	if _, err := r.Command(t.Context(), "ready"); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Command(t.Context(), "ready"); err == nil {
		t.Error("accepted ready during cut")
	}
	release(t, r)
	if _, err := r.Command(t.Context(), "ready"); err != nil {
		t.Fatal(err)
	}
}

type cuttingLab struct {
	*routers.Lab
	t     *testing.T
	nodes map[string]routers.Router
}

func (l cuttingLab) RunStep(ctx context.Context, a engine.Attempt, step engine.StepSpec) (string, error) {
	if step.Cut == nil {
		return "", nil
	}
	if err := l.Cut(ctx, a, 2*time.Second); err != nil {
		return "", err
	}
	for _, node := range l.nodes {
		release(l.t, node.(*router))
	}
	return "", nil
}

func TestCutTimesImport(t *testing.T) {
	folder := t.TempDir()
	nodes := map[string]routers.Router{}
	for _, name := range []string{"edge-1", "edge-2"} {
		nodes[name] = newCutRouter(t, name)
	}
	spec := engine.Spec{
		Variants: []engine.Variant{{Name: "deployment-2s", Cut: "2s", Workload: engine.Reference{ConfigMap: "web-deployment"}}},
		Shared:   engine.Reference{ConfigMap: "web-service"},
		Images:   engine.Images{Absent: []string{"web:v2"}},
		Record:   []string{"api", "cut"},
		Run: []engine.StepSpec{
			{Deploy: &engine.Deploy{}},
			{PatchImage: &engine.PatchImage{Container: "web", Image: "web:v2"}},
			{Cut: &engine.Cut{}},
			{WaitUntil: &engine.WaitUntil{Condition: "converged", Then: "1s", Limit: "2s"}},
		},
	}
	lab := cuttingLab{Lab: routers.NewLab(folder, "uid", spec.Record, nodes), t: t, nodes: nodes}
	status, err := (engine.Runner{Folder: folder, Lab: lab}).Run(t.Context(), spec)
	if err != nil || status.Valid != 1 {
		t.Fatalf("%+v %v", status, err)
	}
	rows, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", filepath.Join(folder, "campaign.duckdb"),
		"select run, node, t_cut, t_restored from cuts order by node").CombinedOutput()
	want := "uid-1,edge-1,2026-12-17 22:46:51.000000001,2026-12-17 22:46:52.000000002\nuid-1,edge-2,2026-12-17 22:46:51.000000001,2026-12-17 22:46:52.000000002"
	if err != nil || strings.TrimSpace(string(rows)) != want {
		t.Fatalf("cuts:\n%s\nwant:\n%s\n%v", rows, want, err)
	}
}
