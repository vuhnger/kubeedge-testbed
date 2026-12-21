package routers

import (
	"context"
	"errors"
	"fmt"
	"io"
	"maps"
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
	CalibrationOnly      bool
	folder, uid          string
	nodes                map[string]Router
	recorders            []recorder
	logging              *edgecore
	ReadClock            func(context.Context) (string, error)
	ReadCloudTrackingLog func() (string, error)
	measurements         bool
	started              time.Time
}

func NewLab(folder, uid string, record []string, nodes map[string]Router) *Lab {
	lab := &Lab{folder: folder, uid: uid, nodes: nodes, measurements: slices.Contains(record, "api") || slices.Contains(record, "clients") || slices.Contains(record, "cut")}
	if slices.Contains(record, "edgecore") || slices.Contains(record, "edgehub") {
		lab.logging = &edgecore{trace: slices.Contains(record, "edgehub")}
		lab.recorders = append(lab.recorders, *lab.logging)
	}
	if slices.Contains(record, "clients") {
		lab.recorders = append(lab.recorders, clients{})
	}
	if slices.Contains(record, "resources") {
		lab.recorders = append(lab.recorders, resources{})
	}
	if slices.Contains(record, "edgemesh") {
		lab.recorders = slices.Insert(lab.recorders, 0, recorder(meshLog{}))
	}
	if slices.Contains(record, "edgehub") {
		lab.recorders = slices.Insert(lab.recorders, 0, recorder(hubTrace{}))
	}
	if slices.Contains(record, "cut") {
		lab.recorders = slices.Insert(lab.recorders, 0, recorder(cutTimes{}))
	}
	return lab
}

func (l *Lab) runID(a engine.Attempt) string { return fmt.Sprintf("%s-%d", l.uid, a.Number) }

func (l *Lab) each(a engine.Attempt, work func(recording) error) error {
	run := l.runID(a)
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
		if _, err := r.Command(ctx, "clean"); err != nil {
			return engine.Unaccounted{Err: err}
		}
		_, err := r.Command(ctx, "ready")
		return err
	})
}

func (l *Lab) Restart(ctx context.Context, a engine.Attempt) error {
	if l.logging != nil {
		if err := l.each(a, func(r recording) error {
			_, err := l.logging.enableLogging(ctx, r)
			return err
		}); err != nil {
			return err
		}
	}
	return l.each(a, func(r recording) error {
		_, err := r.Command(ctx, "restart "+r.run)
		return err
	})
}

func (l *Lab) Reach(ctx context.Context, a engine.Attempt, address string) error {
	return l.each(a, func(r recording) error {
		_, err := r.Command(ctx, "reach "+strings.ReplaceAll(address, ".", "-"))
		return err
	})
}

func (l *Lab) Start(ctx context.Context, a engine.Attempt) error {
	if l.ReadClock != nil {
		l.started = time.Time{}
		if err := l.before(ctx, a); err != nil {
			return err
		}
	}
	return l.each(a, func(r recording) error {
		if err := os.MkdirAll(r.folder, 0700); err != nil {
			return err
		}
		inventory, err := r.Command(ctx, "inventory")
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

func (l *Lab) Cut(ctx context.Context, a engine.Attempt, length, lag time.Duration) error {
	names := slices.Sorted(maps.Keys(l.nodes))
	if len(names) == 0 {
		return nil
	}
	held := names[(a.Number-1)%len(names)]
	return l.each(a, func(r recording) error {
		cut := length
		if r.name == held {
			cut += lag
		}
		_, err := r.Command(ctx, fmt.Sprintf("cut %s %d", r.run, int(cut/time.Second)))
		return err
	})
}

func (r recording) path(prefix string) string {
	return filepath.Join(r.folder, prefix+"-"+r.name)
}

func (l *Lab) Collect(ctx context.Context, a engine.Attempt) error {
	var clockErr error
	if l.ReadClock != nil {
		clockErr = l.after(ctx, a)
	}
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
	return errors.Join(clockErr, err, load(ctx, l.folder, l.runID(a)))
}

func (l *Lab) Close(ctx context.Context) error {
	var stopErr error
	if l.logging != nil {
		stopErr = l.each(engine.Attempt{}, func(r recording) error {
			_, err := r.Command(ctx, "disable "+r.owner)
			return err
		})
	}
	if l.measurements {
		return errors.Join(stopErr, l.results(ctx))
	}
	return stopErr
}

func (r recording) checkBoot(ctx context.Context) error {
	boot, err := r.Command(ctx, "boot")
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
