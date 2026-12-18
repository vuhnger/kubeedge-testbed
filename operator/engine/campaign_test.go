package engine_test

import (
	"context"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
)

type lab struct {
	attempts                    []engine.Attempt
	resets, collections, closed int
}

func (l *lab) Reset(context.Context, engine.Attempt) error { l.resets++; return nil }
func (l *lab) Start(_ context.Context, a engine.Attempt) error {
	l.attempts = append(l.attempts, a)
	return nil
}
func (l *lab) Collect(context.Context, engine.Attempt) error { l.collections++; return nil }
func (l *lab) Close(context.Context) error                   { l.closed++; return nil }

func campaign() engine.Spec {
	return engine.Spec{Start: time.Unix(1700000000, 0).UTC(), Repetitions: 2, Variants: []engine.Variant{{Name: "one"}, {Name: "two"}}, Run: []engine.StepSpec{{Wait: "1ms"}, {Wait: "1ms"}}, StepTimeout: "1s"}
}

type failingLab struct{ lab }

func (l *failingLab) Start(ctx context.Context, a engine.Attempt) error {
	if err := l.lab.Start(ctx, a); err != nil {
		return err
	}
	return context.DeadlineExceeded
}

type unavailableRouter struct{ lab }

func (l *unavailableRouter) Collect(ctx context.Context, a engine.Attempt) error {
	l.collections++
	if l.collections == 1 {
		return engine.Unaccounted{Err: context.DeadlineExceeded}
	}
	return nil
}

func TestLock(t *testing.T) {
	folder := t.TempDir()
	lock, err := engine.Lock(folder)
	if err != nil {
		t.Fatal(err)
	}
	if second, err := engine.Lock(folder); err == nil {
		_ = second.Close()
		t.Fatal("second owner entered the lab")
	}
	if err := lock.Close(); err != nil {
		t.Fatal(err)
	}
	next, err := engine.Lock(folder)
	if err != nil {
		t.Fatal(err)
	}
	if err := next.Close(); err != nil {
		t.Fatal(err)
	}
}

type disconnected struct{ lab }

func (*disconnected) Collect(context.Context, engine.Attempt) error {
	return engine.Unaccounted{Err: context.DeadlineExceeded}
}

func TestCampaignOrder(t *testing.T) {
	t.Run("campaign order", func(t *testing.T) {
		var first []string
		for range 2 {
			routers := &lab{}
			var steps int
			runner := engine.Runner{Folder: t.TempDir(), Lab: routers, Report: func(s engine.Status) {
				if s.Phase == "Measuring" {
					steps++
				}
			}}
			status, err := runner.Run(t.Context(), campaign())
			if err != nil || status.Phase != "Done" || status.Valid != 4 || status.Invalid != 0 || status.Seed != 1700000000 || steps != 8 || routers.resets != 8 || routers.collections != 4 || routers.closed != 1 {
				t.Fatalf("status %+v, routers %+v, steps %d, error %v", status, routers, steps, err)
			}
			var order []string
			counts := map[string]int{}
			for _, a := range routers.attempts {
				order = append(order, a.Variant)
				counts[a.Variant]++
			}
			if counts["one"] != 2 || counts["two"] != 2 {
				t.Fatal(order)
			}
			if first != nil && !reflect.DeepEqual(order, first) {
				t.Fatalf("orders %v and %v", order, first)
			}
			first = order
		}
	})

}

func TestCampaignValidation(t *testing.T) {
	t.Run("invalid campaign", func(t *testing.T) {
		routers := &lab{}
		runner := engine.Runner{Folder: t.TempDir(), Lab: routers}
		bad := campaign()
		bad.Run = nil
		if _, err := runner.Run(t.Context(), bad); err == nil {
			t.Fatal("accepted no steps")
		}
		status, err := runner.Run(t.Context(), campaign())
		if err != nil || status.Valid != 4 || len(routers.attempts) != 4 {
			t.Fatalf("%+v %v", status, err)
		}
	})
}

func TestCampaignRecovery(t *testing.T) {
	t.Run("restart during collection", func(t *testing.T) {
		routers := &lab{}
		ctx, stop := context.WithCancel(t.Context())
		runner := engine.Runner{Folder: t.TempDir(), Lab: routers, Report: func(s engine.Status) {
			if s.Phase == "Collecting" {
				stop()
			}
		}}
		spec := campaign()
		spec.Variants = nil
		spec.Repetitions = 1
		if _, err := runner.Run(ctx, spec); err == nil {
			t.Fatal("expected shutdown before collection")
		}
		runner.Report = nil
		status, err := runner.Run(t.Context(), campaign())
		if err != nil || status.Valid != 1 || status.Invalid != 0 || status.Phase != "Done" || len(routers.attempts) != 1 || routers.collections != 1 || routers.resets != 2 {
			t.Fatalf("%+v %+v %v", status, routers, err)
		}
		if _, err := runner.Run(t.Context(), campaign()); err != nil || routers.closed != 1 {
			t.Fatalf("replayed finished campaign: %+v %v", routers, err)
		}
	})

	t.Run("interrupted measurement", func(t *testing.T) {
		routers := &lab{}
		ctx, stop := context.WithCancel(t.Context())
		runner := engine.Runner{Folder: t.TempDir(), Lab: routers, Report: func(s engine.Status) {
			if s.Phase == "Measuring" && s.Step == 2 {
				stop()
			}
		}}
		spec := campaign()
		spec.ReplaceInvalid = true
		if _, err := runner.Run(ctx, spec); err == nil {
			t.Fatal("missing interruption")
		}
		runner.Report = nil
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Valid != 4 || status.Invalid != 1 || status.Phase != "Done" || len(routers.attempts) != 5 || routers.collections != 5 {
			t.Fatalf("%+v %+v %v", status, routers, err)
		}
		first := routers.attempts[0]
		replacements := 0
		for _, a := range routers.attempts[1:] {
			if a.Position == first.Position && a.Variant == first.Variant && a.Number != first.Number {
				replacements++
			}
		}
		if replacements != 1 {
			t.Fatal(routers.attempts)
		}
	})

	t.Run("interrupted window", func(t *testing.T) {
		ctx, cancel := context.WithCancel(t.Context())
		spec := campaign()
		spec.Repetitions = 1
		spec.Variants = nil
		var stopped time.Time
		runner := engine.Runner{Folder: t.TempDir(), Lab: &lab{}, Report: func(s engine.Status) {
			if s.Phase == "Measuring" && s.Step == 2 {
				stopped = time.Now()
				cancel()
			}
		}}
		if _, err := runner.Run(ctx, spec); err == nil {
			t.Fatal("expected interruption")
		}
		runner.Report = nil
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.End == nil || status.End.After(stopped) || status.Invalid != 1 || status.Cause != "operator interrupted" {
			t.Fatalf("%+v %v", status, err)
		}
	})

	t.Run("lost router", func(t *testing.T) {
		routers := &unavailableRouter{}
		spec := campaign()
		spec.Repetitions = 1
		spec.ReplaceInvalid = true
		runner := engine.Runner{Folder: t.TempDir(), Lab: routers}
		status, err := runner.Run(t.Context(), spec)
		if err == nil || status.Phase != "Collecting" || len(routers.attempts) != 1 {
			t.Fatalf("%+v %+v %v", status, routers, err)
		}
		status, err = runner.Run(t.Context(), spec)
		if err != nil || status.Phase != "Done" || status.Valid != 2 || status.Invalid != 1 || len(routers.attempts) != 3 || routers.collections != 4 {
			t.Fatalf("%+v %+v %v", status, routers, err)
		}
	})
}

func TestCampaignOutage(t *testing.T) {
	t.Run("recorder failure limit", func(t *testing.T) {
		routers := &failingLab{}
		spec := campaign()
		spec.ReplaceInvalid = true
		runner := engine.Runner{Folder: t.TempDir(), Lab: routers}
		for range 2 {
			status, err := runner.Run(t.Context(), spec)
			if err != nil || status.Phase != "Blocked" || status.Valid != 0 || status.Invalid != 3 || len(routers.attempts) != 3 || routers.closed != 1 || status.Cause == "" {
				t.Fatalf("%+v %+v %v", status, routers, err)
			}
		}
	})

	t.Run("unchanged outage", func(t *testing.T) {
		runner := engine.Runner{Folder: t.TempDir(), Lab: &disconnected{}}
		entries := 0
		for range 3 {
			status, err := runner.Run(t.Context(), campaign())
			if err == nil || status.Phase != "Collecting" || status.Cause == "" {
				t.Fatalf("%+v %v", status, err)
			}
			files, err := os.ReadDir(filepath.Join(runner.Folder, "journal"))
			if err != nil {
				t.Fatal(err)
			}
			if entries != 0 && entries != len(files) {
				t.Fatalf("journal grew from %d to %d", entries, len(files))
			}
			entries = len(files)
		}
	})
}

func TestRolloutAccounting(t *testing.T) {
	t.Run("non convergence", func(t *testing.T) {
		l := &rolloutLab{}
		runner := engine.Runner{Folder: t.TempDir(), Lab: l}
		status, err := runner.Run(t.Context(), rollout())
		if err != nil || status.Valid != 1 || status.Invalid != 0 || status.StopReason != "limit" || l.calls != 1 || l.collections != 1 {
			t.Fatalf("%+v %v %+v", status, err, l)
		}
	})

	t.Run("calibration excluded", func(t *testing.T) {
		spec := rollout()
		spec.CalibrationOnly = true
		runner := engine.Runner{Folder: t.TempDir(), Lab: &rolloutLab{}}
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Calibrated != 1 || status.Valid != 0 || status.Invalid != 0 || status.Phase != "Done" {
			t.Fatal(status, err)
		}
	})
}
