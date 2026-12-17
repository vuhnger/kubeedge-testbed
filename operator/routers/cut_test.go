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
		"flock": "#!/bin/sh\nexit 0",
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
		logs, err := filepath.Glob(filepath.Join(r.root, "cut-*-*"))
		complete := err == nil && len(logs) > 0
		for _, log := range logs {
			data, err := os.ReadFile(log)
			complete = complete && err == nil && strings.Count(string(data), "\n") >= 2
		}
		if complete {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("restore timer did not finish")
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func cutRestore(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	ruleset, err := os.ReadFile(filepath.Join(r.root, "nft-ruleset"))
	if err != nil {
		t.Fatal("cut installed no rules: ", err)
	}
	rules := string(ruleset)
	chains := map[string]string{}
	for _, chain := range strings.Split(rules, "chain ")[1:] {
		name, body, _ := strings.Cut(chain, " {")
		chains[name] = body
	}
	for _, order := range []struct{ chain, accept, drop string }{
		{"input", "ip saddr 10.10.0.10 tcp dport 22 accept", "ip saddr 10.10.0.10 drop"},
		{"input", "ip saddr 10.10.0.10 udp sport 123 accept", "ip saddr 10.10.0.10 drop"},
		{"output", "ip daddr 10.10.0.10 tcp sport 22 accept", "ip daddr 10.10.0.10 drop"},
		{"output", "ip daddr 10.10.0.10 udp dport 123 accept", "ip daddr 10.10.0.10 drop"},
		{"forward", "hook forward", "ip saddr 10.10.0.10 drop"},
		{"forward", "hook forward", "ip daddr 10.10.0.10 drop"},
	} {
		body := chains[order.chain]
		accept, drop := strings.Index(body, order.accept), strings.Index(body, order.drop)
		if !strings.Contains(body, "hook "+order.chain) || accept < 0 || drop < 0 || accept > drop {
			t.Errorf("%s chain lacks %q before %q:\n%s", order.chain, order.accept, order.drop, rules)
		}
	}
	if strings.Contains(rules, "reject") {
		t.Errorf("cut rules must drop, never reject:\n%s", rules)
	}
	release(t, r)
	slept, err := os.ReadFile(filepath.Join(r.root, "slept"))
	if err != nil || strings.TrimSpace(string(slept)) != "2" {
		t.Fatalf("cut slept %q before restoring: %v", slept, err)
	}
	times, err := r.Command(t.Context(), "cutlog uid-1")
	want := `{"run":"uid-1","node":"edge-1","cut":"1797547611.000000001","restored":"1797547612.000000002"}`
	if err != nil || times != want {
		t.Fatalf("cut times %q, want %q: %v", times, want, err)
	}
}

func cutInvalid(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	for _, malformed := range []string{"cut x 5", "cut uid-1 0", "cut uid-1 05", "cut uid-1 601", "cut uid-1 5 7", "cut uid-1"} {
		if _, err := r.Command(t.Context(), malformed); err == nil {
			t.Errorf("accepted %q", malformed)
		}
	}
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	release(t, r)
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err == nil {
		t.Error("cut twice for one run")
	}
}

func cutRollback(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	if err := os.WriteFile(filepath.Join(r.root, "ucode"), []byte("#!/bin/sh\nexit 1\n"), 0755); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err == nil {
		t.Error("cut succeeded without a clock")
	}
	if _, err := os.Stat(filepath.Join(r.root, "nft-ruleset")); !os.IsNotExist(err) {
		t.Errorf("failed cut left the link cut: %v", err)
	}
}

func cutStuck(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	nft, err := os.ReadFile(filepath.Join(r.root, "nft"))
	if err != nil {
		t.Fatal(err)
	}
	stuck := strings.Replace(string(nft), `"delete table inet testbed-cut") rm nft-ruleset ;;`, `"delete table inet testbed-cut") exit 1 ;;`, 1)
	if err := os.WriteFile(filepath.Join(r.root, "nft"), []byte(stuck), 0755); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	release(t, r)
	if _, err := r.Command(t.Context(), "cutlog uid-1"); err == nil {
		t.Error("reported a stuck cut as restored")
	}
	if _, err := r.Command(t.Context(), "ready"); err == nil {
		t.Error("accepted ready while still cut")
	}
	if err := os.Remove(filepath.Join(r.root, "nft-ruleset")); err != nil {
		t.Fatal(err)
	}
	times, err := r.Command(t.Context(), "cutlog uid-1")
	want := `{"run":"uid-1","node":"edge-1","cut":"1797547611.000000001","restored":null}`
	if err != nil || times != want {
		t.Errorf("cut times after manual restore %q, want %q: %v", times, want, err)
	}
}

func cutLateManualRestore(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(r.root, "nft-ruleset")); err != nil {
		t.Fatal(err)
	}
	release(t, r)
	times, err := r.Command(t.Context(), "cutlog uid-1")
	want := `{"run":"uid-1","node":"edge-1","cut":"1797547611.000000001","restored":null}`
	if err != nil || times != want {
		t.Fatalf("cut times %q, want %q: %v", times, want, err)
	}
}

func cutManualRestore(t *testing.T) {
	r := newCutRouter(t, "edge-1")
	if _, err := r.Command(t.Context(), "cut uid-1 2"); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(r.root, "nft-ruleset")); err != nil {
		t.Fatal(err)
	}
	times, err := r.Command(t.Context(), "cutlog uid-1")
	want := `{"run":"uid-1","node":"edge-1","cut":"1797547611.000000001","restored":null}`
	if err != nil || times != want {
		t.Fatalf("cut times %q, want %q: %v", times, want, err)
	}
	release(t, r)
}

func cutReady(t *testing.T) {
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

func cutImport(t *testing.T) {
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

func TestCut(t *testing.T) {
	t.Run("restore", cutRestore)
	t.Run("invalid", cutInvalid)
	t.Run("rollback", cutRollback)
	t.Run("stuck", cutStuck)
	t.Run("manual restore", cutManualRestore)
	t.Run("late manual restore", cutLateManualRestore)
	t.Run("ready", cutReady)
	t.Run("import", cutImport)
}
