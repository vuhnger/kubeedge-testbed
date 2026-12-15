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
	wallClockStepLimit = 10 * time.Millisecond
	cloudTrackingLog   = "/run/host-chrony/tracking.log"
	piAddress          = "10.10.0.10"
	trackingTimeLayout = "2006-01-02 15:04:05"
	trackingFieldCount = 14
	trackingLogMargin  = time.Second
)

type clockReading struct {
	Start, Finish             time.Time
	Raw, Boot, Daemon, Source string
	BoundMS, OffsetMS         float64
}

type clockSet struct {
	MaxCombinedMS       float64
	Hosts               map[string]clockReading
	WindowBoundMS       map[string]float64 `json:",omitempty"`
	MaxWindowCombinedMS float64            `json:",omitempty"`
	Wall, Elapsed       time.Duration
	Failure             string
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
	offset, err := selectedOffset(lines[3:], r.Source)
	r.OffsetMS = offset * 1000
	return r, err
}

func selectedOffset(lines []string, source string) (float64, error) {
	var offset float64
	var selected, settled bool
	for _, line := range lines {
		fields := strings.Split(line, ",")
		switch {
		case len(fields) == 10 && fields[1] == "*" && fields[2] == source:
			reach, err := strconv.ParseUint(fields[5], 8, 8)
			if err != nil || reach == 0 {
				return 0, errors.New("time source unreachable")
			}
			value, err := seconds(fields[7])
			if err != nil {
				return 0, err
			}
			offset, selected = value, true
		case len(fields) == 8 && fields[0] == source:
			samples, err := strconv.Atoi(fields[1])
			settled = err == nil && samples > 3
		}
	}
	if !selected || !settled {
		return 0, fmt.Errorf("need a selected source past the first three samples: %s", source)
	}
	return offset, nil
}

func compareElapsed(wall, elapsed, limit time.Duration) error {
	if wall < 0 || elapsed < 0 || (wall-elapsed).Abs() > limit {
		return fmt.Errorf("clock discrepancy: wall %v, monotonic %v", wall, elapsed)
	}
	return nil
}

func (s *clockSet) check(previous map[string]clockReading) error {
	readings := s.Hosts
	cloud, ok := readings["cloud"]
	if !ok || len(readings) < 2 {
		return errors.New("missing cloud or router clocks")
	}
	s.MaxCombinedMS = 0
	for name, r := range readings {
		if name != "cloud" {
			s.MaxCombinedMS = max(s.MaxCombinedMS, r.BoundMS+cloud.BoundMS)
		}
	}
	for name, r := range readings {
		if previous != nil {
			before, ok := previous[name]
			if !ok || r.Daemon != before.Daemon || r.Boot != before.Boot {
				return fmt.Errorf("%s: clock identity changed", name)
			}
		}
		if name == "cloud" {
			continue
		}
		if r.Source != piAddress {
			return fmt.Errorf("%s is not following the Pi", name)
		}
	}
	return nil
}

func largestLoggedMaxError(log string, from, to time.Time, requiredSource string) (float64, error) {
	var largest float64
	first, last := from.Add(-trackingLogMargin).Truncate(time.Second), to.Add(trackingLogMargin)
	for line := range strings.Lines(log) {
		fields := strings.Fields(line)
		if len(fields) != trackingFieldCount {
			continue
		}
		logged, err := time.Parse(trackingTimeLayout, fields[0]+" "+fields[1])
		if err != nil || logged.Before(first) || logged.After(last) {
			continue
		}
		maxError, err := seconds(fields[13])
		if err != nil {
			return 0, err
		}
		largest = max(largest, 1000*maxError)
		if logged.Before(from.Truncate(time.Second)) || logged.After(to) {
			continue
		}
		if fields[7] == "?" {
			return 0, fmt.Errorf("chrony was not synchronised at %s", logged.Format(trackingTimeLayout))
		}
		if requiredSource != "" && fields[2] != requiredSource {
			return 0, fmt.Errorf("chrony followed %s instead of %s at %s", fields[2], requiredSource, logged.Format(trackingTimeLayout))
		}
	}
	return largest, nil
}

func (s *clockSet) boundWindow(before map[string]clockReading, logs map[string]string) error {
	bounds := map[string]float64{}
	for name, r := range s.Hosts {
		start, ok := before[name]
		if !ok {
			return fmt.Errorf("%s: missing the clock reading before the run", name)
		}
		requiredSource := piAddress
		if name == "cloud" {
			requiredSource = ""
		}
		logged, err := largestLoggedMaxError(logs[name], start.Start, r.Finish, requiredSource)
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		bounds[name] = max(start.BoundMS, r.BoundMS, logged)
	}
	var largestCombined float64
	for name, bound := range bounds {
		if name != "cloud" {
			largestCombined = max(largestCombined, bound+bounds["cloud"])
		}
	}
	s.WindowBoundMS, s.MaxWindowCombinedMS = bounds, largestCombined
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

func CloudTracking() (string, error) {
	return readRotatedLog(cloudTrackingLog)
}

func readRotatedLog(path string) (string, error) {
	previous, previousErr := os.ReadFile(path + ".1")
	current, currentErr := os.ReadFile(path)
	switch {
	case previousErr != nil && !errors.Is(previousErr, os.ErrNotExist):
		return "", previousErr
	case currentErr != nil && !errors.Is(currentErr, os.ErrNotExist):
		return "", currentErr
	case previousErr != nil && currentErr != nil:
		return "", currentErr
	}
	return string(previous) + string(current), nil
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

func (l *Lab) trackingLogs(ctx context.Context, a engine.Attempt, since time.Time) (map[string]string, error) {
	cloud, cloudErr := l.ReadCloudTracking()
	logs := map[string]string{"cloud": cloud}
	var mu sync.Mutex
	routerErr := l.each(a, func(r recording) error {
		log, err := r.Command(ctx, "clocklog "+strconv.FormatInt(since.Add(-trackingLogMargin).Unix(), 10))
		mu.Lock()
		logs[r.name] = log
		mu.Unlock()
		return err
	})
	return logs, errors.Join(cloudErr, routerErr)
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
			err = set.check(nil)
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
		err = errors.Join(readErr, set.check(before.Hosts), compareElapsed(set.Wall, set.Elapsed, wallClockStepLimit))
		if err == nil {
			var logs map[string]string
			if logs, err = l.trackingLogs(ctx, a, before.Hosts["cloud"].Start); err == nil {
				err = set.boundWindow(before.Hosts, logs)
			}
		}
	}
	if err != nil {
		set.Failure = err.Error()
	}
	return errors.Join(err, engine.SaveJSON(path, set))
}
