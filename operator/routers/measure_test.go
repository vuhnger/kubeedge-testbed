package routers

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestMeasurementImportReplaysWithoutDuplicatesAndUsesTheLastV1(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "uid-1")
	if err := os.MkdirAll(filepath.Join(root, "journal"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	rows := []string{}
	for seq, version := range []string{"v1", "v2", "v1", "v2", "v1"} {
		rows = append(rows, fmt.Sprintf(`{"client":"a","node":"a","seq":%d,"sent":"2026-12-14T12:00:0%dZ","mono_ms":%d,"outcome":"answer","version":"%s","lag_ms":0,"latency_ms":1}`, seq, seq, seq*1000, version))
	}
	rows[2] = strings.Replace(rows[2], `"latency_ms":1`, `"latency_ms":1250`, 1)
	rows = append(rows, `{"client":"a","final":true,"slots":5,"completed":5,"missed":0,"dropped":0}`)
	for name, data := range map[string]string{
		"client-a.jsonl": strings.Join(rows, "\n"), "client-a.jsonl.verified": "",
		"client-unverified.jsonl": "bad", "api.verified": "",
		"pods.jsonl":  `{"at":"2026-12-14T12:00:01.500Z","type":"LIST","resourceVersion":"12","object":{"items":[]}}`,
		"nodes.jsonl": "", "events.jsonl": "",
		"steady.json":              `"2026-12-14T12:00:00Z"`,
		"apply.json":               `{"apply_sent":"2026-12-14T12:00:00.990Z","t_apply":"2026-12-14T12:00:01Z"}`,
		"convergence.json":         `{"first":{"a":"2026-12-14T12:00:03.250Z"},"final":{"a":true}}`,
		"clock-before.json":        `{"Hosts":{"cloud":{"BoundMS":2.5,"Boot":"abc"}}}`,
		"clock-after.json":         `{"Hosts":{"cloud":{"BoundMS":2.5,"Boot":"abc"}},"WindowBoundMS":{"cloud":2,"a":3},"MaxWindowCombinedMS":5}`,
		"../journal/00000001.json": `{"attempt":1,"variant":"d","phase":"Resting","Position":1,"end":"2026-12-14T12:00:03.500Z","stopReason":"converged"}`,
	} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(data+"\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	lab := NewLab(root, "uid", []string{"api", "clients"}, nil)
	for range 2 {
		if err := load(t.Context(), lab.folder, "uid-1"); err != nil {
			t.Fatal(err)
		}
		if err := lab.Close(t.Context()); err != nil {
			t.Fatal(err)
		}
	}
	query := `SELECT (FROM requests SELECT count(*)), (FROM api SELECT count(*)),(FROM clocks SELECT count(*)),(FROM counts SELECT sum(completed)),delay_ms,overlapping_reply, t_v2_after_reply IS NULL, clock_bound_ms, switch_order FROM switches;`
	data, err := exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), query).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "5,1,2,5,-250.0,true,true,5.0,before" {
		t.Fatal(string(data), err)
	}
	lab.CalibrationOnly = true
	if err := lab.Close(t.Context()); err != nil {
		t.Fatal(err)
	}
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), "SELECT valid,calibration_only FROM attempts;").CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "false,true" {
		t.Fatal(string(data), err)
	}
	broken := `UPDATE records SET payload=json_merge_patch(payload,'{"latency_ms":1e30}') WHERE source='client-a' AND (payload->>'seq')='0';
 SELECT delay_ms,last_v1_reply IS NULL,t_v2_after_reply IS NULL,overlapping_reply FROM switches;
 UPDATE records SET payload=json_merge_patch(payload,'{"latency_ms":1}') WHERE source='client-a' AND (payload->>'seq')='2';
 SELECT overlapping_reply IS NULL FROM switches;
 UPDATE records SET payload=json_merge_patch(payload,'{"latency_ms":1}') WHERE source='client-a' AND (payload->>'seq')='0';
 SELECT overlapping_reply IS FALSE FROM switches;`
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), broken).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "-250.0,true,true,true\ntrue\ntrue" {
		t.Fatal(string(data), err)
	}
	orders := `UPDATE run_files SET payload='{"WindowBoundMS":{"cloud":124,"a":124}}' WHERE name='clock-after'; SELECT switch_order FROM switches;
 UPDATE run_files SET payload='{"WindowBoundMS":{"cloud":124,"a":125}}' WHERE name='clock-after'; SELECT switch_order FROM switches;
 UPDATE run_files SET payload='{"first":{"a":"2026-12-14T12:00:02.500Z"},"final":{"a":true}}' WHERE name='convergence'; SELECT delay_ms, switch_order FROM switches;
 UPDATE run_files SET payload='{"WindowBoundMS":{"cloud":250,"a":250}}' WHERE name='clock-after'; SELECT switch_order FROM switches;
 DELETE FROM run_files WHERE name='clock-after'; SELECT clock_bound_ms IS NULL, switch_order IS NULL FROM switches;`
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), orders).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "before\nundecided\n500.0,after\nundecided\ntrue,true" {
		t.Fatal(string(data), err)
	}
}

func TestAPIOnlyImportWithNoSnapshotsReusesOnlyTheSameInputs(t *testing.T) {
	folder := t.TempDir()
	dir := filepath.Join(folder, "uid-1")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	for _, file := range []string{"api.verified", "nodes.jsonl", "events.jsonl", "pods.jsonl"} {
		if err := os.WriteFile(filepath.Join(dir, file), nil, 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, "nodes.jsonl"), []byte(`{"at":"2026-12-14T12:00:01Z","type":"LIST","resourceVersion":"1","object":{"items":[]}}`), 0600); err != nil {
		t.Fatal(err)
	}
	lab := NewLab(folder, "uid", []string{"api"}, nil)
	if err := load(t.Context(), lab.folder, "uid-1"); err != nil {
		t.Fatal(err)
	}
	path := os.Getenv("PATH")
	t.Setenv("PATH", t.TempDir())
	if err := load(t.Context(), lab.folder, "uid-1"); err != nil {
		t.Fatal("repeated unchanged import", err)
	}
	if err := os.WriteFile(filepath.Join(dir, "client-a.jsonl.verified"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := load(t.Context(), lab.folder, "uid-1"); err == nil {
		t.Fatal("skipped new input")
	}
	t.Setenv("PATH", path)
}
