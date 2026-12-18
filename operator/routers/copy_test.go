package routers

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
)

type remoteLog struct {
	data         string
	copyErr      error
	descriptions int
}

func (r *remoteLog) Command(_ context.Context, command string) (string, error) {
	r.descriptions++
	if command != "describe edgecore 3" {
		return "", fmt.Errorf("wrong offset: %s", command)
	}
	return fmt.Sprintf("3 %x", sha256.Sum256([]byte("new"))), nil
}

func (r *remoteLog) CopyRange(_ context.Context, _ string, offset, length int64, w io.Writer) error {
	if offset != 3 || length != 3 {
		return fmt.Errorf("wrong byte range %d %d", offset, length)
	}
	if r.copyErr != nil {
		return r.copyErr
	}
	_, err := io.WriteString(w, r.data)
	return err
}

func TestRecording_fetch(t *testing.T) {
	t.Run("transport failure", func(t *testing.T) {
		for _, problem := range []error{errInvalidRange, io.ErrUnexpectedEOF} {
			router := &remoteLog{copyErr: problem}
			attempt := recording{Router: router}
			err := attempt.fetch(t.Context(), edgeLog, 3, filepath.Join(t.TempDir(), "log"))
			var unavailable engine.Unaccounted
			if !errors.Is(err, problem) || errors.As(err, &unavailable) != (problem != errInvalidRange) {
				t.Fatal(problem, err)
			}
		}
	})
	t.Run("resume range", func(t *testing.T) {
		target := filepath.Join(t.TempDir(), "edgecore.log")
		router := &remoteLog{}
		attempt := recording{Router: router}
		for _, bad := range []string{"ne", "bad", "newer"} {
			router.data = bad
			if err := attempt.fetch(t.Context(), edgeLog, 3, target); err == nil {
				t.Fatal("accepted", bad)
			}
			if _, err := os.Stat(target); !os.IsNotExist(err) {
				t.Fatal("published partial log")
			}
		}
		router.data = "new"
		for range 2 {
			if err := attempt.fetch(t.Context(), edgeLog, 3, target); err != nil {
				t.Fatal(err)
			}
		}
		data, err := os.ReadFile(target)
		if err != nil || string(data) != "new" || router.descriptions != 1 {
			t.Fatalf("%q %d %v", data, router.descriptions, err)
		}
	})
}

func writeCollectorFile(t *testing.T, dir, node, fields string) {
	t.Helper()
	path := filepath.Join(dir, "collector-uid-1-"+node+".jsonl")
	row := "{" + fields + `,"ts":"2026-12-14T12:00:00Z","mono_ms":0}` + "\n"
	if err := os.WriteFile(path, []byte(row), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path+".verified", nil, 0600); err != nil {
		t.Fatal(err)
	}
}

type importFixture struct {
	folder, dir, database string
}

func newImportFixture(t *testing.T, nodes ...string) importFixture {
	t.Helper()
	folder := t.TempDir()
	f := importFixture{folder: folder, dir: filepath.Join(folder, "uid-1"), database: filepath.Join(folder, "campaign.duckdb")}
	if err := os.MkdirAll(filepath.Join(f.dir, "imported"), 0700); err != nil {
		t.Fatal(err)
	}
	for _, node := range nodes {
		f.add(t, node)
	}
	if err := load(t.Context(), folder, "uid-1"); err != nil {
		t.Fatal(err)
	}
	return f
}

func (f importFixture) add(t *testing.T, node string) {
	t.Helper()
	writeCollectorFile(t, f.dir, node, fmt.Sprintf(`"run":"uid-1","node":%q,"seq":0`, node))
}

func (f importFixture) firstRow(t *testing.T) string {
	t.Helper()
	row, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", f.database, "select rowid from collector where node='edge-1'").CombinedOutput()
	if err != nil {
		t.Fatalf("%s %v", row, err)
	}
	return string(row)
}

func (f importFixture) checkRows(t *testing.T) {
	t.Helper()
	rows, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", f.database, "select count(*), count(distinct node), countif(seq=0) from collector").CombinedOutput()
	if err != nil || string(rows) != "2,2,2\n" {
		t.Fatalf("%s %v", rows, err)
	}
}

func TestLoad(t *testing.T) {
	t.Run("import retry", func(t *testing.T) {
		t.Run("late router", func(t *testing.T) {
			f := newImportFixture(t, "edge-1")
			original := f.firstRow(t)
			path := os.Getenv("PATH")
			t.Setenv("PATH", t.TempDir())
			if err := load(t.Context(), f.folder, "uid-1"); err != nil {
				t.Fatalf("unchanged retry called DuckDB: %v", err)
			}
			f.add(t, "edge-2")
			if err := load(t.Context(), f.folder, "uid-1"); err == nil {
				t.Fatal("skipped import after another router recovered")
			}
			t.Setenv("PATH", path)
			if err := load(t.Context(), f.folder, "uid-1"); err != nil {
				t.Fatal(err)
			}
			f.checkRows(t)
			if f.firstRow(t) != original {
				t.Fatal("late router rewrote a previously imported sample")
			}
		})
		t.Run("snapshot restore", func(t *testing.T) {
			f := newImportFixture(t, "edge-1")
			earlier, err := os.ReadFile(f.database)
			if err != nil {
				t.Fatal(err)
			}
			f.add(t, "edge-2")
			if err := load(t.Context(), f.folder, "uid-1"); err != nil {
				t.Fatal(err)
			}
			if err := engine.WriteFile(f.database, earlier); err != nil {
				t.Fatal(err)
			}
			if err := load(t.Context(), f.folder, "uid-1"); err != nil {
				t.Fatal(err)
			}
			f.checkRows(t)
		})
		t.Run("duplicate repair", func(t *testing.T) {
			f := newImportFixture(t, "edge-1", "edge-2")
			if output, err := exec.Command("duckdb", "-no-agent", f.database, "update collector set seq=1 where node='edge-1'; insert into collector from collector where node='edge-2'").CombinedOutput(); err != nil {
				t.Fatalf("%s %v", output, err)
			}
			if err := load(t.Context(), f.folder, "uid-1"); err != nil {
				t.Fatal(err)
			}
			f.checkRows(t)
		})
		t.Run("prior run", func(t *testing.T) {
			f := newImportFixture(t, "edge-1", "edge-2")
			if output, err := exec.Command("duckdb", "-no-agent", f.database, "insert into collector (run,node,seq,mono_ms) values ('older','edge-1',0,800); update collector set mono_ms=900 where run='uid-1'").CombinedOutput(); err != nil {
				t.Fatalf("%s %v", output, err)
			}
			if err := load(t.Context(), f.folder, "uid-1"); err != nil {
				t.Fatal(err)
			}
			rows, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", f.database, "select run,count(*),sum(mono_ms) from collector group by run order by run").CombinedOutput()
			if err != nil || string(rows) != "older,1,800\nuid-1,2,0\n" {
				t.Fatalf("%s %v", rows, err)
			}
		})
	})
	t.Run("unknown samples", func(t *testing.T) {
		for _, fields := range []string{
			`"run":"uid-1","node":"edge-1","Seq":0`,
			`"run":"uid-1","node":null,"seq":0`,
			`"run":"another","node":"edge-1","seq":0`,
		} {
			folder := t.TempDir()
			dir := filepath.Join(folder, "uid-1")
			if err := os.Mkdir(dir, 0700); err != nil {
				t.Fatal(err)
			}
			writeCollectorFile(t, dir, "edge-1", fields)
			const want = "invalid collector sample"
			if err := load(t.Context(), folder, "uid-1"); err == nil || !strings.Contains(err.Error(), want) {
				t.Errorf("load %s: got %v, want %q", fields, err, want)
			}
		}
	})
	t.Run("api only", func(t *testing.T) {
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
	})
}

func TestRecording_checkSamples(t *testing.T) {
	node := recording{name: "edge-1", run: "uid-1", window: 3 * time.Second}
	collectorLines := func(monos ...int64) string {
		var rows strings.Builder
		start := time.Date(2026, 12, 14, 12, 0, 0, 0, time.UTC)
		for seq, mono := range monos {
			ts := start.Add(time.Duration(mono) * time.Millisecond).Format(time.RFC3339Nano)
			fmt.Fprintf(&rows, `{"run":"uid-1","node":"edge-1","seq":%d,"ts":%q,"mono_ms":%d}`+"\n", seq, ts, mono)
		}
		return rows.String()
	}
	cases := []struct {
		name    string
		file    string
		wantErr bool
	}{
		{"one per second", collectorLines(0, 1000, 2000, 3000), false},
		{"late within the slot", collectorLines(0, 1000, 2400, 3000), false},
		{"missing sample", collectorLines(0, 1000, 3000, 4000), true},
		{"too few for the window", collectorLines(0, 1000, 2000), true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "collector.jsonl")
			if err := os.WriteFile(path, []byte(c.file), 0600); err != nil {
				t.Fatal(err)
			}
			if err := node.checkSamples(path); (err != nil) != c.wantErr {
				t.Fatalf("checkSamples() error = %v, want error %v", err, c.wantErr)
			}
		})
	}
}
