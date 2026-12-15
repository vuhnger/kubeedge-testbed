package routers

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
)

const (
	clockLimit        = 10 * time.Millisecond
	maxFrequencyError = 15e-6
	ntpdataFieldCount = 38
	piAddress         = "10.10.0.10"
)

type clockReading struct {
	Start, Finish                 time.Time
	Raw, Boot, Daemon, Source     string
	BoundMS, OffsetMS, HopBoundMS float64
	HasHop                        bool
}

type clockSet struct {
	OverLimit     bool
	MaxHopBoundMS float64
	Hosts         map[string]clockReading
	Wall, Elapsed time.Duration
	Failure       string
}

func seconds(field string) (float64, error) {
	value, err := strconv.ParseFloat(field, 64)
	if err != nil || math.IsNaN(value) || math.IsInf(value, 0) {
		return 0, fmt.Errorf("invalid clock value %q", field)
	}
	return value, nil
}

func parseClock(raw string) (clockReading, error) {
	r := clockReading{Raw: raw}
	lines := strings.Split(strings.TrimSpace(raw), "\n")
	if len(lines) < 5 || lines[0] == "" || lines[1] == "" {
		return r, errors.New("missing clock identity or readings")
	}
	r.Boot, r.Daemon = lines[0], lines[1]
	tracking := strings.Split(lines[2], ",")
	if len(tracking) != 14 || tracking[13] != "Normal" {
		return r, errors.New("chrony is not synchronised")
	}
	r.Source = tracking[1]
	residual, e1 := seconds(tracking[4])
	delay, e2 := seconds(tracking[10])
	dispersion, e3 := seconds(tracking[11])
	if err := errors.Join(e1, e2, e3); err != nil {
		return r, err
	}
	if delay < 0 || dispersion < 0 {
		return r, errors.New("negative root distance component")
	}
	r.BoundMS = 1000 * (math.Abs(residual) + dispersion + delay/2)
	source, err := selectedSource(lines[3:], r.Source)
	if err != nil {
		return r, err
	}
	r.OffsetMS = source.offset * 1000
	if source.hasPeer {
		r.HasHop = true
		r.HopBoundMS = 1000 * (math.Abs(residual) + source.peerDelay/2 + source.peerDispersion + maxFrequencyError*source.sampleAge)
	}
	return r, nil
}

type sourceReading struct {
	offset, sampleAge, peerDelay, peerDispersion float64
	hasPeer                                      bool
}

func selectedSource(lines []string, source string) (sourceReading, error) {
	var s sourceReading
	var selected, settled bool
	for _, line := range lines {
		fields := strings.Split(line, ",")
		switch {
		case len(fields) == 10 && fields[1] == "*" && fields[2] == source:
			reach, err := strconv.ParseUint(fields[5], 8, 8)
			if err != nil || reach == 0 {
				return s, errors.New("time source unreachable")
			}
			age, e1 := seconds(fields[6])
			offset, e2 := seconds(fields[7])
			if err := errors.Join(e1, e2); err != nil {
				return s, err
			}
			if age < 0 {
				return s, errors.New("negative sample age")
			}
			s.sampleAge, s.offset, selected = age, offset, true
		case len(fields) == 8 && fields[0] == source:
			samples, err := strconv.Atoi(fields[1])
			settled = err == nil && samples > 3
		case len(fields) == ntpdataFieldCount && fields[0] == source:
			delay, e1 := seconds(fields[19])
			dispersion, e2 := seconds(fields[20])
			if err := errors.Join(e1, e2); err != nil {
				return s, err
			}
			if delay < 0 || dispersion < 0 {
				return s, errors.New("negative peer distance component")
			}
			s.peerDelay, s.peerDispersion, s.hasPeer = delay, dispersion, true
		}
	}
	if !selected || !settled {
		return s, fmt.Errorf("need a selected source past the first three samples: %s", source)
	}
	return s, nil
}

func compareElapsed(wall, elapsed, limit time.Duration) error {
	if wall < 0 || elapsed < 0 || (wall-elapsed).Abs() > limit {
		return fmt.Errorf("clock discrepancy: wall %v, monotonic %v", wall, elapsed)
	}
	return nil
}

func (s *clockSet) check(previous map[string]clockReading, calibrationOnly bool) error {
	readings := s.Hosts
	if _, ok := readings["cloud"]; !ok || len(readings) < 2 {
		return errors.New("missing cloud or router clocks")
	}
	s.MaxHopBoundMS = 0
	var missingHop []string
	for name, r := range readings {
		if name == "cloud" {
			continue
		}
		if !r.HasHop {
			missingHop = append(missingHop, name)
			continue
		}
		bound := r.HopBoundMS
		if before, ok := previous[name]; ok {
			bound = max(bound, before.HopBoundMS) + 1000*maxFrequencyError*s.Elapsed.Seconds()
		}
		s.MaxHopBoundMS = max(s.MaxHopBoundMS, bound)
	}
	s.OverLimit = s.MaxHopBoundMS >= float64(clockLimit.Milliseconds())
	if len(missingHop) > 0 {
		return fmt.Errorf("no measurement of the hop to the Pi from %v", missingHop)
	}
	for name, r := range readings {
		if previous != nil {
			before, ok := previous[name]
			if !ok || r.Daemon != before.Daemon || r.Boot != before.Boot {
				return fmt.Errorf("%s: clock identity changed", name)
			}
			if name != "cloud" && math.Abs(r.OffsetMS-before.OffsetMS) > float64(clockLimit.Milliseconds()) {
				return fmt.Errorf("%s: clock offset changed by over 10ms", name)
			}
		}
		if name == "cloud" {
			continue
		}
		if r.Source != piAddress {
			return fmt.Errorf("%s is not following the Pi", name)
		}
	}
	if s.OverLimit && !calibrationOnly {
		return fmt.Errorf("router-to-Pi clock bound %.4fms", s.MaxHopBoundMS)
	}
	return nil
}

func chronyInvocation(directory string) (string, error) {
	id, err := os.Readlink(filepath.Join(directory, "invocation:chrony.service"))
	if err != nil {
		return "", err
	}
	if _, err := hex.DecodeString(id); err != nil || len(id) != 32 {
		return "", errors.New("invalid chrony invocation ID")
	}
	return id, nil
}

func CloudClock(ctx context.Context) (string, error) {
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return "", err
	}
	id, err := chronyInvocation("/run/host-units")
	if err != nil {
		return "", err
	}
	raw, err := exec.CommandContext(ctx, "chronyc", "-nc", "-h", "127.0.0.1", "-m", "tracking", "sources", "sourcestats").CombinedOutput()
	return strings.TrimSpace(string(boot)) + "\n" + id + "\n" + string(raw), err
}

func readClock(ctx context.Context, read func(context.Context) (string, error)) (clockReading, error) {
	start := time.Now().UTC()
	raw, err := read(ctx)
	r, parseErr := parseClock(raw)
	r.Start, r.Finish = start, time.Now().UTC()
	return r, errors.Join(err, parseErr)
}

func (l *Lab) clocks(ctx context.Context, a engine.Attempt) (clockSet, error) {
	cloud, cloudErr := readClock(ctx, l.ReadClock)
	set := clockSet{Hosts: map[string]clockReading{"cloud": cloud}}
	var mu sync.Mutex
	routerErr := l.each(a, func(r recording) error {
		sample, err := readClock(ctx, func(ctx context.Context) (string, error) { return r.Command(ctx, "clock") })
		mu.Lock()
		set.Hosts[r.name] = sample
		mu.Unlock()
		return err
	})
	return set, errors.Join(cloudErr, routerErr)
}

func (l *Lab) before(ctx context.Context, a engine.Attempt) error {
	dir := filepath.Join(l.folder, l.runID(a))
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	for n := 1; ; n++ {
		start := time.Now()
		set, err := l.clocks(ctx, a)
		if err == nil {
			err = set.check(nil, l.CalibrationOnly)
		}
		if err == nil {
			l.started = start
			return engine.SaveJSON(filepath.Join(dir, "clock-before.json"), set)
		}
		set.Failure = err.Error()
		if writeErr := engine.SaveJSON(filepath.Join(dir, fmt.Sprintf("clock-wait-%04d.json", n)), set); writeErr != nil {
			return writeErr
		}
		if timeout := engine.Wait(16 * time.Second).Execute(ctx); timeout != nil {
			return errors.Join(err, timeout)
		}
	}
}

func (l *Lab) after(ctx context.Context, a engine.Attempt) error {
	dir := filepath.Join(l.folder, l.runID(a))
	path := filepath.Join(dir, "clock-after.json")
	data, err := os.ReadFile(path)
	if err == nil {
		var recorded clockSet
		if err := json.Unmarshal(data, &recorded); err != nil {
			return err
		}
		if recorded.Failure != "" {
			return errors.New(recorded.Failure)
		}
		return nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	set, err := l.clocks(ctx, a)
	end := time.Now()
	set.Wall = end.UTC().Sub(l.started.UTC())
	set.Elapsed = end.Sub(l.started)
	if l.started.IsZero() {
		err = errors.New("operator restarted before end clock checks")
	}
	if err == nil {
		data, readErr := os.ReadFile(filepath.Join(dir, "clock-before.json"))
		var before clockSet
		if readErr == nil {
			readErr = json.Unmarshal(data, &before)
		}
		err = errors.Join(readErr, set.check(before.Hosts, l.CalibrationOnly), compareElapsed(set.Wall, set.Elapsed, clockLimit))
	}
	if err != nil {
		set.Failure = err.Error()
	}
	return errors.Join(err, engine.SaveJSON(path, set))
}
