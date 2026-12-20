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
type cutTimes struct{}
type meshLog struct{}
type hubTrace struct{}

const meshSince = "20060102150405"

func (meshLog) start(_ context.Context, r recording) error {
	return engine.WriteFile(r.path("mesh-since"), []byte(time.Now().UTC().Format(meshSince)))
}

func (meshLog) collect(ctx context.Context, r recording) error {
	since, err := os.ReadFile(r.path("mesh-since"))
	if err != nil {
		return err
	}
	if _, err := time.Parse(meshSince, string(since)); err != nil {
		return fmt.Errorf("invalid mesh log start %q", since)
	}
	if _, err := r.Command(ctx, "meshlog "+r.run+" "+string(since)); err != nil {
		return err
	}
	local := r.path("edgemesh") + ".log"
	if err := r.fetch(ctx, "mesh-"+r.run, 0, local); err != nil {
		return err
	}
	if _, err := r.Command(ctx, "remove mesh-"+r.run); err != nil {
		return engine.Unaccounted{Err: err}
	}
	return engine.WriteFile(local+".verified", nil)
}

func (hubTrace) start(ctx context.Context, r recording) error {
	_, err := r.Command(ctx, "trace "+r.run)
	return err
}

func (hubTrace) collect(ctx context.Context, r recording) error {
	if _, err := r.Command(ctx, "release "+r.run); err != nil {
		return engine.Unaccounted{Err: err}
	}
	for _, file := range []struct{ remote, local string }{
		{"capture-" + r.run, r.path("capture") + ".pcap"},
		{"sockets-" + r.run, r.path("sockets") + ".log"},
	} {
		if err := r.fetch(ctx, file.remote, 0, file.local); err != nil {
			return err
		}
		if _, err := r.Command(ctx, "remove "+file.remote); err != nil {
			return engine.Unaccounted{Err: err}
		}
		if err := engine.WriteFile(file.local+".verified", nil); err != nil {
			return err
		}
	}
	return nil
}

func (cutTimes) start(context.Context, recording) error { return nil }

func (cutTimes) collect(ctx context.Context, r recording) error {
	times, err := r.Command(ctx, "cutlog "+r.run)
	if err != nil {
		return err
	}
	if times != "" {
		times += "\n"
	}
	local := r.path("cut") + ".jsonl"
	if err := engine.WriteFile(local, []byte(times)); err != nil {
		return err
	}
	return engine.WriteFile(local+".verified", nil)
}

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

type runImport struct {
	database os.FileInfo
	files    []string
}

var lastImport atomic.Pointer[runImport]

func alreadyLoaded(database string, files []string) bool {
	last := lastImport.Load()
	if last == nil || !slices.Equal(last.files, files) {
		return false
	}
	info, err := os.Stat(database)
	return err == nil && os.SameFile(info, last.database) && info.Size() == last.database.Size() && info.ModTime().Equal(last.database.ModTime())
}

func verifiedFiles(dir string, markers []string) (collectors, observations, meshes []string) {
	for _, path := range markers {
		name := filepath.Base(path)
		switch {
		case strings.HasPrefix(name, "edgemesh-"):
			meshes = append(meshes, quoteSQL(strings.TrimSuffix(path, ".verified")))
		case name == "api.verified":
			for _, stream := range []string{"nodes", "pods", "events"} {
				observations = append(observations, quoteSQL(filepath.Join(dir, stream+".jsonl")))
			}
		case strings.HasPrefix(name, "client-"), strings.HasPrefix(name, "cut-"):
			observations = append(observations, quoteSQL(strings.TrimSuffix(path, ".verified")))
		case strings.HasPrefix(name, "collector-"):
			collectors = append(collectors, quoteSQL(strings.TrimSuffix(path, ".verified")))
		}
	}
	return collectors, observations, meshes
}

func load(ctx context.Context, folder, run string) error {
	dir := filepath.Join(folder, run)
	markers, err := filepath.Glob(filepath.Join(dir, "*.verified"))
	if err != nil || len(markers) == 0 {
		return err
	}
	snapshots, err := filepath.Glob(filepath.Join(dir, "*.json"))
	if err != nil {
		return err
	}
	database := filepath.Join(folder, "campaign.duckdb")
	files := slices.Concat(markers, snapshots)
	if alreadyLoaded(database, files) {
		return nil
	}
	collectors, observations, meshes := verifiedFiles(dir, markers)
	vars := "SET VARIABLE run=" + quoteSQL(run) + ";\n"
	var failures []error
	if len(collectors) > 0 {
		failures = append(failures, importSQL(ctx, folder, "load.sql", vars+"SET VARIABLE collector_files=["+strings.Join(collectors, ",")+"];"))
	}
	if len(observations) > 0 {
		failures = append(failures, loadMeasurements(ctx, folder, vars, observations, meshes, snapshots))
	}
	if err := errors.Join(failures...); err != nil {
		return err
	}
	if info, err := os.Stat(database); err == nil {
		lastImport.Store(&runImport{database: info, files: files})
	}
	return nil
}

// sampleInterval matches -interval in ansible/files/collector.init.
const sampleInterval = time.Second

func (r recording) checkSamples(path string) error {
	file, err := os.Open(path)
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()
	lines := bufio.NewScanner(file)
	interval := sampleInterval.Milliseconds()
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
		if sample.Run != r.run || sample.Node != r.name || sample.TS.IsZero() || sample.Seq == nil || *sample.Seq != seq || sample.Mono == nil || *sample.Mono/interval != seq || *sample.Mono-last > interval*3/2 {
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
	if seq <= int64(r.window/sampleInterval) {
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

func loadMeasurements(ctx context.Context, folder, vars string, files, meshes, snapshots []string) error {
	var paths []string
	for _, path := range snapshots {
		paths = append(paths, quoteSQL(path))
	}
	vars += fmt.Sprintf("SET VARIABLE files=[%s]; SET VARIABLE meshes=[%s]::VARCHAR[]; SET VARIABLE snapshots=[%s]::VARCHAR[];", strings.Join(files, ","), strings.Join(meshes, ","), strings.Join(paths, ","))
	if err := importSQL(ctx, folder, "measure.sql", vars); err != nil {
		return err
	}
	return engine.WriteFile(filepath.Join(folder, "measurements.loaded"), nil)
}

func (l *Lab) results(ctx context.Context) error {
	if _, err := os.Stat(filepath.Join(l.folder, "measurements.loaded")); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return err
	}
	vars := fmt.Sprintf("SET VARIABLE calibration=%t; SET VARIABLE uid=%s; SET VARIABLE journal=%s;", l.CalibrationOnly, quoteSQL(l.uid), quoteSQL(filepath.Join(l.folder, "journal", "*.json")))
	return importSQL(ctx, l.folder, "results.sql", vars)
}
