package routers

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
)

type edgecore struct{}
type resources struct{}

const edgeLog = "/root/measure/edgecore.log"

func (edgecore) start(ctx context.Context, r recording) error {
	offset, err := r.Command(ctx, fmt.Sprintf(`set -eu
cd /root/measure
[ ! -e edgecore-logging-stopping ]
if [ -e edgecore-logging ]; then
 [ "$(cat edgecore-logging)" = '%[1]s' ] || { echo "another campaign owns EdgeCore logging" >&2; exit 1; }
else
 echo '%[1]s' > edgecore-logging
 touch edgecore.log
 /etc/init.d/edgecore restart >&2
fi
until grep -q 'Websocket connect to cloud access successful' edgecore.log && grep -q ' 0A000A0A:2710 01 ' /proc/net/tcp; do sleep 1; done
wc -c < edgecore.log`, r.owner))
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
	return "/root/measure/collector-" + r.run + "-" + r.name + ".jsonl"
}

func (resources) start(ctx context.Context, r recording) error {
	_, err := r.Command(ctx, fmt.Sprintf(`set -eu
/etc/init.d/collector start '%s' >&2
sleep 1
[ -s '%s' ] || { logread -e collector | tail -n 5 >&2; exit 1; }`, r.run, r.collectorLog()))
	return err
}

func (resources) collect(ctx context.Context, r recording) error {
	_, err := r.Command(ctx, `set -eu
if pidof collector >/dev/null; then
 /etc/init.d/collector stop
 while pidof collector >/dev/null; do sleep 1; done
fi`)
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	local := filepath.Join(r.folder, filepath.Base(r.collectorLog()))
	if err := r.fetch(ctx, r.collectorLog(), 0, local); err != nil {
		return err
	}
	_, err = r.Command(ctx, "rm -f '"+r.collectorLog()+"'")
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	return r.checkSamples(local)
}

func (r recording) fetch(ctx context.Context, remote string, offset int64, local string) error {
	if _, err := os.Stat(local); err == nil {
		return nil
	}
	description, err := os.ReadFile(local + ".range")
	if errors.Is(err, os.ErrNotExist) {
		result, err := r.Command(ctx, fmt.Sprintf(`set -eu
size="$(wc -c < '%[1]s')"
length="$((size - %[2]d))"
echo "$length"
if [ "$length" -gt 0 ]; then tail -c +%[3]d '%[1]s' | head -c "$length"; fi | sha256sum | cut -d' ' -f1`, remote, offset, offset+1))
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

func load(ctx context.Context, folder, run string) error {
	sql, err := os.ReadFile("load.sql")
	if err != nil {
		return err
	}
	files := filepath.Join(folder, run, "collector-*.jsonl")
	variables := fmt.Sprintf("SET VARIABLE run = '%s';\nSET VARIABLE collector_files = '%s';\n", run, strings.ReplaceAll(files, "'", "''"))
	command := exec.CommandContext(ctx, "duckdb", "-no-agent", "-bail", filepath.Join(folder, "campaign.duckdb"))
	command.Stdin = strings.NewReader(variables + string(sql))
	if output, err := command.CombinedOutput(); err != nil {
		return fmt.Errorf("load %s: %w: %s", run, err, output)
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
