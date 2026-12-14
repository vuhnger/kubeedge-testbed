package routers

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
)

type Router interface {
	Command(context.Context, string) (string, error)
	CopyRange(context.Context, string, int64, int64, io.Writer) error
}

type recording struct {
	Router
	window                   time.Duration
	name, folder, run, owner string
}

type recorder interface {
	start(context.Context, recording) error
	collect(context.Context, recording) error
}

type Lab struct {
	folder, uid string
	nodes       map[string]Router
	recorders   []recorder
	logging     bool
}

func NewLab(folder, uid string, record []string, nodes map[string]Router) *Lab {
	lab := &Lab{folder: folder, uid: uid, nodes: nodes}
	if slices.Contains(record, "edgecore") {
		lab.logging = true
		lab.recorders = append(lab.recorders, edgecore{})
	}
	if slices.Contains(record, "resources") {
		lab.recorders = append(lab.recorders, resources{})
	}
	return lab
}

func (l *Lab) each(a engine.Attempt, work func(recording) error) error {
	run := fmt.Sprintf("%s-%d", l.uid, a.Number)
	failures := make(chan error, len(l.nodes))
	var tasks sync.WaitGroup
	for name, node := range l.nodes {
		tasks.Go(func() {
			r := recording{Router: node, window: a.Window, name: name, run: run, owner: l.uid, folder: filepath.Join(l.folder, run)}
			if err := work(r); err != nil {
				failures <- fmt.Errorf("%s: %w", name, err)
			}
		})
	}
	tasks.Wait()
	close(failures)
	var errs []error
	for err := range failures {
		errs = append(errs, err)
	}
	return errors.Join(errs...)
}

func (l *Lab) Reset(ctx context.Context, a engine.Attempt) error {
	return l.each(a, func(r recording) error {
		_, err := r.Command(ctx, `set -eu
pidof edgecore >/dev/null
grep -q ' 0A000A0A:2710 01 ' /proc/net/tcp
running="$(crictl ps --name '^(web|client|node-exporter)$' -q)"
[ -z "$running" ] || { echo "workload or node-exporter still running" >&2; exit 1; }
if pidof collector >/dev/null || ls /root/measure/collector-*.jsonl >/dev/null 2>&1; then
 echo "finish the earlier collection first" >&2
 exit 1
fi`)
		return err
	})
}

func (l *Lab) Start(ctx context.Context, a engine.Attempt) error {
	return l.each(a, func(r recording) error {
		if err := os.MkdirAll(r.folder, 0700); err != nil {
			return err
		}
		inventory, err := r.Command(ctx, `set -eu
cat /proc/sys/kernel/hostname
cat /proc/sys/kernel/random/boot_id
sha256sum /usr/bin/edgecore /usr/bin/collector
df /root/measure`)
		if err != nil {
			return err
		}
		fields := strings.Fields(inventory)
		if len(fields) < 2 || fields[0] != r.name {
			return fmt.Errorf("wrong router inventory %q", inventory)
		}
		if err := engine.WriteFile(r.path("inventory"), []byte(inventory)); err != nil {
			return err
		}
		for _, rec := range l.recorders {
			if err := rec.start(ctx, r); err != nil {
				return err
			}
		}
		return nil
	})
}

func (r recording) path(prefix string) string {
	return filepath.Join(r.folder, prefix+"-"+r.name)
}

func (l *Lab) Collect(ctx context.Context, a engine.Attempt) error {
	err := l.each(a, func(r recording) error {
		if _, err := os.Stat(r.path("collected")); err == nil {
			return nil
		}
		var failures []error
		for _, rec := range slices.Backward(l.recorders) {
			failures = append(failures, rec.collect(ctx, r))
		}
		failures = append(failures, r.checkBoot(ctx))
		if err := errors.Join(failures...); err != nil {
			return err
		}
		return engine.WriteFile(r.path("collected"), nil)
	})
	if err != nil {
		return err
	}
	for _, rec := range l.recorders {
		if _, ok := rec.(resources); ok {
			return load(ctx, l.folder, fmt.Sprintf("%s-%d", l.uid, a.Number))
		}
	}
	return nil
}

func (l *Lab) Close(ctx context.Context) error {
	if !l.logging {
		return nil
	}
	return l.each(engine.Attempt{}, func(r recording) error {
		_, err := r.Command(ctx, fmt.Sprintf(`set -eu
cd /root/measure
if [ -f edgecore-logging ] && [ "$(cat edgecore-logging)" = '%[1]s' ]; then
 mv edgecore-logging edgecore-logging-stopping
fi
if [ -f edgecore-logging-stopping ] && [ "$(cat edgecore-logging-stopping)" = '%[1]s' ]; then
 /etc/init.d/edgecore restart
 rm -f edgecore-logging-stopping
fi`, r.owner))
		return err
	})
}

func (r recording) checkBoot(ctx context.Context) error {
	boot, err := r.Command(ctx, "cat /proc/sys/kernel/random/boot_id")
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	if err := engine.WriteFile(r.path("boot-end"), []byte(boot)); err != nil {
		return err
	}
	data, err := os.ReadFile(r.path("inventory"))
	if err != nil {
		return err
	}
	fields := strings.Fields(string(data))
	if len(fields) < 2 || fields[1] != boot {
		return errors.New("router boot ID changed during measurement")
	}
	return nil
}
