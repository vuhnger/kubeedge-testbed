package routers

import (
	"bufio"
	"context"
	"crypto/sha256"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
)

//go:embed *.sql
var scripts embed.FS

type edgecore struct{}
type resources struct{}

const edgeLog = "edgecore"

func (edgecore) start(ctx context.Context, r recording) error {
	offset, err := r.Command(ctx, "enable "+r.owner)
	if err != nil {
		return err
	}
	return engine.WriteFile(r.path("offset"), []byte(offset))
}

func (edgecore) collect(ctx context.Context, r recording) error {
	data, err := os.ReadFile(r.path("offset"))
	if err != nil {
		return err
	}
	offset, err := strconv.ParseInt(strings.TrimSpace(string(data)), 10, 64)
	if err != nil || offset < 0 {
		return fmt.Errorf("invalid log offset %q", data)
	}
	return r.fetch(ctx, edgeLog, offset, r.path("edgecore")+".log")
}

func (r recording) collectorLog() string {
	return "collector-" + r.run + "-" + r.name + ".jsonl"
}

func (resources) start(ctx context.Context, r recording) error {
	_, err := r.Command(ctx, "start "+r.run)
	return err
}

func (resources) collect(ctx context.Context, r recording) error {
	_, err := r.Command(ctx, "stop "+r.run)
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	local := filepath.Join(r.folder, filepath.Base(r.collectorLog()))
	if err := r.fetch(ctx, r.run, 0, local); err != nil {
		return err
	}
	_, err = r.Command(ctx, "remove "+r.run)
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	if err := r.checkSamples(local); err != nil {
		return err
	}
	return engine.WriteFile(local+".verified", nil)
}

func (r recording) fetch(ctx context.Context, remote string, offset int64, local string) error {
	if _, err := os.Stat(local); err == nil {
		return nil
	}
	description, err := os.ReadFile(local + ".range")
	if errors.Is(err, os.ErrNotExist) {
		result, err := r.Command(ctx, fmt.Sprintf("describe %s %d", remote, offset))
		if err != nil {
			return err
		}
		description = []byte(result)
		if err := engine.WriteFile(local+".range", description); err != nil {
			return err
		}
	} else if err != nil {
		return err
	}
	fields := strings.Fields(string(description))
	if len(fields) != 2 {
		return fmt.Errorf("%s: expected length and checksum, got %q", remote, description)
	}
	length, err := strconv.ParseInt(fields[0], 10, 64)
	if err != nil || length < 0 {
		return fmt.Errorf("%s shorter than offset %d", remote, offset)
	}
	partial, err := os.Create(local + ".partial")
	if err != nil {
		return err
	}
	defer func() { _ = os.Remove(partial.Name()) }()
	defer func() { _ = partial.Close() }()
	checksum := sha256.New()
	if length > 0 {
		if err := r.CopyRange(ctx, remote, offset, length, io.MultiWriter(partial, checksum)); err != nil {
			if errors.Is(err, errInvalidRange) {
				return err
			}
			return engine.Unaccounted{Err: err}
		}
	}
	copied, err := partial.Seek(0, io.SeekCurrent)
	if err != nil {
		return err
	}
	if copied != length || hex.EncodeToString(checksum.Sum(nil)) != fields[1] {
		return fmt.Errorf("%s: size or checksum differs", remote)
	}
	return engine.Publish(partial, local)
}

func quoteSQL(value string) string {
	return "'" + strings.ReplaceAll(value, "'", "''") + "'"
}

type collectorImport struct {
	database os.FileInfo
	files    []string
}

var lastImport atomic.Pointer[collectorImport]

func load(ctx context.Context, folder, run string) error {
	verified, err := filepath.Glob(filepath.Join(folder, run, "collector-*.jsonl.verified"))
	if err != nil || len(verified) == 0 {
		return err
	}
	database := filepath.Join(folder, "campaign.duckdb")
	if last := lastImport.Load(); last != nil && slices.Equal(last.files, verified) {
		info, err := os.Stat(database)
		if err == nil && os.SameFile(info, last.database) && info.Size() == last.database.Size() && info.ModTime().Equal(last.database.ModTime()) {
			return nil
		}
	}
	files := make([]string, 0, len(verified))
	for _, path := range verified {
		files = append(files, quoteSQL(strings.TrimSuffix(path, ".verified")))
	}
	variables := fmt.Sprintf("SET VARIABLE run = %s;\nSET VARIABLE collector_files = [%s];\n", quoteSQL(run), strings.Join(files, ","))
	if err := importSQL(ctx, folder, "load.sql", variables); err != nil {
		return err
	}
	if info, err := os.Stat(database); err == nil {
		lastImport.Store(&collectorImport{database: info, files: verified})
	}
	return nil
}

func (r recording) checkSamples(path string) error {
	file, err := os.Open(path)
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()
	lines := bufio.NewScanner(file)
	var seq, last int64
	var previous time.Time
	for lines.Scan() {
		var sample struct {
			Node, Run string
			Seq       *int64
			TS        time.Time
			Mono      *int64 `json:"mono_ms"`
		}
		if err := json.Unmarshal(lines.Bytes(), &sample); err != nil {
			return err
		}
		if sample.Run != r.run || sample.Node != r.name || sample.TS.IsZero() || sample.Seq == nil || *sample.Seq != seq || sample.Mono == nil || *sample.Mono/5000 != seq || *sample.Mono-last > 7500 {
			return fmt.Errorf("missing or invalid sample %d", seq)
		}
		if seq > 0 {
			if err := compareElapsed(sample.TS.Sub(previous), time.Duration(*sample.Mono-last)*time.Millisecond, 50*time.Millisecond); err != nil {
				return err
			}
		}
		previous = sample.TS
		last = *sample.Mono
		seq++
	}
	if err := lines.Err(); err != nil {
		return err
	}
	if seq <= int64(r.window/(5*time.Second)) {
		return fmt.Errorf("only %d samples for %s", seq, r.window)
	}
	return nil
}

func importSQL(ctx context.Context, folder, script, variables string) error {
	sql, err := scripts.ReadFile(script)
	if err != nil {
		return err
	}
	command := exec.CommandContext(ctx, "duckdb", "-no-agent", "-bail", filepath.Join(folder, "campaign.duckdb"))
	command.Stdin = strings.NewReader(variables + "\n" + string(sql))
	if output, err := command.CombinedOutput(); err != nil {
		return fmt.Errorf("%s: %w: %s", script, err, output)
	}
	return nil
}

func (l *Lab) loadMeasurements(ctx context.Context, run string) error {
	dir := filepath.Join(l.folder, run)
	verified, err := filepath.Glob(filepath.Join(dir, "client-*.jsonl.verified"))
	if err != nil {
		return err
	}
	var files []string
	for _, path := range verified {
		files = append(files, quoteSQL(strings.TrimSuffix(path, ".verified")))
	}
	if _, err := os.Stat(filepath.Join(dir, "api.verified")); err == nil {
		for _, name := range []string{"nodes", "pods", "events"} {
			files = append(files, quoteSQL(filepath.Join(dir, name+".jsonl")))
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if len(files) == 0 {
		return nil
	}
	vars := fmt.Sprintf("SET VARIABLE run=%s; SET VARIABLE files=[%s]; SET VARIABLE snapshots=%s;", quoteSQL(run), strings.Join(files, ","), quoteSQL(filepath.Join(dir, "*.json")))
	if err := importSQL(ctx, l.folder, "measure.sql", vars); err != nil {
		return err
	}
	return engine.WriteFile(filepath.Join(l.folder, "measurements.loaded"), nil)
}

func (l *Lab) results(ctx context.Context) error {
	if _, err := os.Stat(filepath.Join(l.folder, "measurements.loaded")); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return err
	}
	vars := fmt.Sprintf("SET VARIABLE uid=%s; SET VARIABLE journal=%s;", quoteSQL(l.uid), quoteSQL(filepath.Join(l.folder, "journal", "*.json")))
	return importSQL(ctx, l.folder, "results.sql", vars)
}
