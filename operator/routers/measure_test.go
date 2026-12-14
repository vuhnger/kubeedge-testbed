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
		"../journal/00000001.json": `{"attempt":1,"variant":"d","phase":"Resting","Position":1,"end":"2026-12-14T12:00:03.500Z","stopReason":"converged"}`,
	} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(data+"\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	lab := NewLab(root, "uid", []string{"api", "clients"}, nil)
	for range 2 {
		if err := lab.loadMeasurements(t.Context(), "uid-1"); err != nil {
			t.Fatal(err)
		}
		if err := lab.Close(t.Context()); err != nil {
			t.Fatal(err)
		}
	}
	query := `SELECT (FROM requests SELECT count(*)), (FROM api SELECT count(*)),(FROM clocks SELECT count(*)),(FROM counts SELECT sum(completed)),delay_ms FROM switches;`
	data, err := exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), query).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "5,1,1,5,-250.0" {
		t.Fatal(string(data), err)
	}
}
