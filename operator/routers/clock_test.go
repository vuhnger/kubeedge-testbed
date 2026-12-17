package routers

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const clockSample = `boot-1
123
0A0A000A,10.10.0.10,4,1797264632.694654971,-0.000250000,0.0000,0.0,0.0,0.0,0.0,0.004,0.00075,16.3,Normal
^,*,10.10.0.10,3,4,377,11,0.00002,0.00002,0.003
10.10.0.10,54,35,858,-0.001,0.077,-0.000000014,0.000041187`

func TestParseClock(t *testing.T) {
	r, err := parseClock(clockSample)
	if err != nil || math.Abs(r.BoundMS-3) > 0.000001 {
		t.Fatal(r, err)
	}
	for _, input := range []string{"", strings.Replace(clockSample, "Normal", "Not synchronised", 1), strings.Replace(clockSample, "-0.000250000", "NaN", 1), strings.Replace(clockSample, ",54,", ",3,", 1), strings.Replace(clockSample, ",*,", ",?,", 1), strings.Replace(clockSample, ",0.004,", ",-0.04,", 1)} {
		if _, err := parseClock(input); err == nil {
			t.Fatal("accepted", input)
		}
	}
}

func TestClockSet_check(t *testing.T) {
	t.Run("previous mismatch", func(t *testing.T) {
		r, err := parseClock(clockSample)
		if err != nil {
			t.Fatal(err)
		}
		readings := map[string]clockReading{"cloud": r, "edge-1": r}
		if err := (&clockSet{Hosts: readings}).check(nil); err != nil {
			t.Fatal(err)
		}
		for _, problem := range []string{"daemon", "boot", "source"} {
			bad := r
			switch problem {
			case "daemon":
				bad.Daemon = "124"
			case "boot":
				bad.Boot = "reboot"
			case "source":
				bad.Source = "other"
			}
			if err := (&clockSet{Hosts: map[string]clockReading{"cloud": r, "edge-1": bad}}).check(readings); err == nil {
				t.Fatal(problem)
			}
		}
		if err := compareElapsed(time.Second, 1051*time.Millisecond, 50*time.Millisecond); err == nil {
			t.Fatal("missed step")
		}
	})
	t.Run("wrong source", func(t *testing.T) {
		set := clockSet{Hosts: map[string]clockReading{
			"cloud":  {BoundMS: 4},
			"edge-1": {Source: "10.10.0.10", BoundMS: 2},
			"edge-2": {Source: "other", BoundMS: 7},
		}}
		if err := set.check(nil); err == nil || set.MaxCombinedMS != 11 {
			t.Fatal(err, set)
		}
	})
}

type clockRouter struct {
	Router
	sample, tracking, lastLogRequest string
	trackingErr                      error
}

func (c *clockRouter) Command(_ context.Context, command string) (string, error) {
	if strings.HasPrefix(command, "clocklog ") {
		c.lastLogRequest = command
		return c.tracking, c.trackingErr
	}
	return c.sample, nil
}

func trackingRow(source string, at time.Time, leap string, maxError float64) string {
	return fmt.Sprintf("%s %-15s  4    -28.406      0.051  2.6e-06 %s  1  1.2e-05 -3.0e-07  4.4e-02  2.5e-03  %.3e\n", at.UTC().Format(trackingTimeLayout), source, leap, maxError)
}

func beforeStart(t *testing.T, folder string) time.Time {
	data, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-before.json"))
	var before clockSet
	if err == nil {
		err = json.Unmarshal(data, &before)
	}
	if err != nil {
		t.Fatal(err)
	}
	return before.Hosts["cloud"].Start
}

const trackingHeader = `====================================================================================================================
   Date (UTC) Time     IP Address   St   Freq ppm   Skew ppm     Offset L Co  Offset sd Rem. corr. Root delay Root disp. Max. error
====================================================================================================================
`

func newClockLab(t *testing.T, node *clockRouter, cloudLog string) (*Lab, string) {
	folder := t.TempDir()
	lab := NewLab(folder, "uid", nil, map[string]Router{"edge-1": node})
	lab.ReadClock = func(context.Context) (string, error) { return clockSample, nil }
	lab.ReadCloudTrackingLog = func() (string, error) { return cloudLog, nil }
	return lab, folder
}

func readAfter(t *testing.T, folder string, attempt int) clockSet {
	data, err := os.ReadFile(filepath.Join(folder, fmt.Sprintf("uid-%d", attempt), "clock-after.json"))
	if err != nil {
		t.Fatal(err)
	}
	var set clockSet
	if err := json.Unmarshal(data, &set); err != nil {
		t.Fatal(err)
	}
	return set
}

func TestLab_before(t *testing.T) {
	t.Run("rejected reading", func(t *testing.T) {
		node := &clockRouter{sample: strings.Replace(clockSample, "Normal", "Not synchronised", 1)}
		lab, folder := newClockLab(t, node, trackingHeader)
		a := engine.Attempt{Number: 1}
		ctx, stop := context.WithCancel(t.Context())
		stop()
		if err := lab.before(ctx, a); err == nil {
			t.Fatal("accepted an unsynchronised router")
		}
		raw, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-wait-0001.json"))
		if err != nil || !strings.Contains(string(raw), "chrony is not synchronised") {
			t.Fatal(string(raw), err)
		}
		a.Number = 2
		node.sample = clockSample
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		node.sample = strings.Replace(clockSample, "boot-1", "boot-2", 1)
		if err := lab.after(t.Context(), a); err == nil {
			t.Fatal("missed reboot")
		}
		node.sample = clockSample
		if err := lab.after(t.Context(), a); err == nil {
			t.Fatal("lost failed check during retry")
		}
	})
}

func TestLab_after(t *testing.T) {
	t.Run("large bound", func(t *testing.T) {
		node := &clockRouter{sample: strings.Replace(clockSample, ",0.004,", ",0.04,", 1), tracking: trackingHeader}
		lab, folder := newClockLab(t, node, trackingHeader)
		a := engine.Attempt{Number: 1}
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		if err := lab.after(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		set := readAfter(t, folder, 1)
		if math.Abs(set.MaxCombinedMS-24) > 1e-9 || math.Abs(set.WindowBoundMS["edge-1"]-21) > 1e-9 || math.Abs(set.MaxWindowCombinedMS-24) > 1e-9 {
			t.Fatal(set)
		}
	})
	t.Run("window bounds", func(t *testing.T) {
		node := &clockRouter{sample: clockSample}
		cloudLog := trackingHeader
		lab, folder := newClockLab(t, node, "")
		lab.ReadCloudTrackingLog = func() (string, error) { return cloudLog, nil }
		a := engine.Attempt{Number: 1}
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		start := beforeStart(t, folder)
		node.tracking = trackingHeader + trackingRow(piAddress, start.Add(-time.Minute), "N", 0.090) + trackingRow(piAddress, start, "N", 0.007) + trackingRow(piAddress, start.Add(time.Minute), "N", 0.080)
		cloudLog = trackingHeader + trackingRow("129.240.2.6", start.Add(-time.Hour), "N", 0.070) + trackingRow("129.240.2.6", start, "N", 0.012)
		if err := lab.after(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		set := readAfter(t, folder, 1)
		if math.Abs(set.WindowBoundMS["edge-1"]-7) > 1e-9 || math.Abs(set.WindowBoundMS["cloud"]-12) > 1e-9 || math.Abs(set.MaxWindowCombinedMS-19) > 1e-9 {
			t.Fatal(set)
		}
		data, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-before.json"))
		if err != nil || strings.Contains(string(data), "WindowBoundMS") {
			t.Fatal("the reading before the run claims a window bound", string(data), err)
		}
		if node.lastLogRequest != fmt.Sprintf("clocklog %d", start.Add(-time.Second).Unix()) {
			t.Fatal(node.lastLogRequest, start)
		}
	})
	t.Run("unsynchronised", func(t *testing.T) {
		for _, host := range []string{"cloud", "edge-1"} {
			node := &clockRouter{sample: clockSample, tracking: trackingHeader}
			cloudLog := trackingHeader
			lab, folder := newClockLab(t, node, "")
			lab.ReadCloudTrackingLog = func() (string, error) { return cloudLog, nil }
			a := engine.Attempt{Number: 1}
			if err := lab.before(t.Context(), a); err != nil {
				t.Fatal(err)
			}
			unsynchronised := trackingHeader + trackingRow(piAddress, beforeStart(t, folder), "?", 0.001)
			if host == "cloud" {
				cloudLog = unsynchronised
			} else {
				node.tracking = unsynchronised
			}
			if err := lab.after(t.Context(), a); err == nil || !strings.Contains(err.Error(), host) || !strings.Contains(err.Error(), "not synchronised") {
				t.Fatal(host, err)
			}
			if set := readAfter(t, folder, 1); set.Failure == "" || set.WindowBoundMS != nil {
				t.Fatal(host, set)
			}
		}
	})
	t.Run("wrong source", func(t *testing.T) {
		node := &clockRouter{sample: clockSample, tracking: trackingHeader}
		lab, folder := newClockLab(t, node, trackingHeader)
		a := engine.Attempt{Number: 1}
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		start := beforeStart(t, folder)
		node.tracking = trackingHeader + trackingRow("192.168.1.1", start, "N", 0.001) + trackingRow(piAddress, start, "N", 0.001)
		if err := lab.after(t.Context(), a); err == nil || !strings.Contains(err.Error(), "192.168.1.1") {
			t.Fatal(err)
		}
		if set := readAfter(t, folder, 1); set.WindowBoundMS != nil {
			t.Fatal(set)
		}
	})
	t.Run("log read error", func(t *testing.T) {
		node := &clockRouter{sample: clockSample, tracking: trackingHeader, trackingErr: errors.New("no tracking log")}
		lab, folder := newClockLab(t, node, trackingHeader)
		a := engine.Attempt{Number: 1}
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		if err := lab.after(t.Context(), a); err == nil {
			t.Fatal("accepted a run without the router's tracking log")
		}
		if set := readAfter(t, folder, 1); set.Failure == "" || set.WindowBoundMS != nil || set.MaxWindowCombinedMS != 0 {
			t.Fatal(set)
		}
	})
	t.Run("missing cloud log", func(t *testing.T) {
		node := &clockRouter{sample: clockSample, tracking: trackingHeader}
		lab, _ := newClockLab(t, node, trackingHeader)
		lab.ReadCloudTrackingLog = func() (string, error) { return "", os.ErrNotExist }
		a := engine.Attempt{Number: 1}
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		if err := lab.after(t.Context(), a); err == nil {
			t.Fatal("accepted a run without the Pi's tracking log")
		}
	})
}

func TestClockSet_windowBounds(t *testing.T) {
	set := clockSet{Hosts: map[string]clockReading{"cloud": {BoundMS: 1}, "edge-1": {BoundMS: 1}}}
	if err := set.windowBounds(map[string]clockReading{"cloud": {}}, map[string]string{}); err == nil || !strings.Contains(err.Error(), "edge-1") {
		t.Fatal(err)
	}
}

func TestChronyInvocation(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "invocation:chrony.service")
	if _, err := chronyInvocation(dir); err == nil {
		t.Fatal("missing invocation accepted")
	}
	for _, id := range []string{"fbff81801cc441548b673adb74df26d2", "fecd81801cc441548b673adb74df26d2"} {
		tmp := filepath.Join(dir, "new")
		if err := os.Symlink(id, tmp); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(tmp, path); err != nil {
			t.Fatal(err)
		}
		if got, err := chronyInvocation(dir); err != nil || got != id {
			t.Fatal(got, err)
		}
	}
}

func TestReadTrackingLog(t *testing.T) {
	path := filepath.Join(t.TempDir(), "tracking.log")
	if _, err := readTrackingLog(path); err == nil {
		t.Fatal("accepted a missing tracking log")
	}
	if err := os.WriteFile(path, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := readTrackingLog(path); err != nil || got != "" {
		t.Fatal(got, err)
	}
	if err := os.WriteFile(path, []byte("current\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := readTrackingLog(path); err != nil || got != "current\n" {
		t.Fatal(got, err)
	}
	if err := os.WriteFile(path+".1", []byte("previous\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := readTrackingLog(path); err != nil || got != "current\nprevious\n" {
		t.Fatal(got, err)
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if got, err := readTrackingLog(path); err != nil || got != "previous\n" {
		t.Fatal("a rotation before chrony's next update failed the read", got, err)
	}
}

func TestMaxErrorInWindow(t *testing.T) {
	from := time.Date(2026, 12, 15, 10, 0, 10, 400_000_000, time.UTC)
	to := from.Add(30 * time.Second)
	tests := []struct {
		name, row string
		want      float64
		fails     bool
	}{
		{"two seconds before", trackingRow(piAddress, from.Add(-2*time.Second), "N", 0.050), 0, false},
		{"one second before", trackingRow(piAddress, from.Add(-time.Second), "N", 0.004), 4, false},
		{"inside", trackingRow(piAddress, from, "N", 0.006), 6, false},
		{"one second after", trackingRow(piAddress, to.Add(time.Second), "N", 0.005), 5, false},
		{"two seconds after", trackingRow(piAddress, to.Add(2*time.Second), "N", 0.060), 0, false},
		{"unsynchronised before", trackingRow(piAddress, from.Add(-time.Second), "?", 0.009), 9, false},
		{"other source before", trackingRow("192.168.1.1", from.Add(-time.Second), "N", 0.009), 9, false},
		{"unsynchronised after", trackingRow(piAddress, to.Add(time.Second), "?", 0.009), 9, false},
		{"unsynchronised inside", trackingRow(piAddress, from, "?", 0.001), 0, true},
		{"other source inside", trackingRow("192.168.1.1", to, "N", 0.001), 0, true},
	}
	for _, tt := range tests {
		got, err := maxErrorInWindow(trackingHeader+tt.row, from, to, piAddress)
		if (err != nil) != tt.fails || math.Abs(got-tt.want) > 1e-9 {
			t.Errorf("%s: got %v, %v", tt.name, got, err)
		}
	}
}
