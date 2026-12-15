package routers

import (
	"context"
	"encoding/json"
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

func TestClockAllowanceAndSynchronisation(t *testing.T) {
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

func TestEveryPairMustStayWithinTheClockAllowance(t *testing.T) {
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
}

type clockRouter struct {
	Router
	sample, tracking, lastLogRequest string
}

func (c *clockRouter) Command(_ context.Context, command string) (string, error) {
	if strings.HasPrefix(command, "clocklog ") {
		c.lastLogRequest = command
		return c.tracking, nil
	}
	return c.sample, nil
}

func trackingLine(at time.Time, leap string, maxErrorSeconds float64) string {
	return fmt.Sprintf("%s 10.10.0.10       4    -28.406      0.051  2.6e-06 %s  1  1.2e-05 -3.0e-07  4.4e-02  2.5e-03  %.3e\n", at.UTC().Format(trackingTimeLayout), leap, maxErrorSeconds)
}

const trackingHeader = `====================================================================================================================
   Date (UTC) Time     IP Address   St   Freq ppm   Skew ppm     Offset L Co  Offset sd Rem. corr. Root delay Root disp. Max. error
====================================================================================================================
`

func clockLab(t *testing.T, node *clockRouter, cloudTracking string) (*Lab, string) {
	folder := t.TempDir()
	lab := NewLab(folder, "uid", nil, map[string]Router{"edge-1": node})
	lab.ReadClock = func(context.Context) (string, error) { return clockSample, nil }
	lab.ReadCloudTracking = func() (string, error) { return cloudTracking, nil }
	return lab, folder
}

func readClockAfter(t *testing.T, folder string, attempt int) clockSet {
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

func TestClockCheckKeepsARejectedReadingAndReusesPostRunEvidence(t *testing.T) {
	node := &clockRouter{sample: strings.Replace(clockSample, "Normal", "Not synchronised", 1)}
	lab, folder := clockLab(t, node, trackingHeader)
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
}

func TestALargeCombinedBoundIsRecordedAndNotRejected(t *testing.T) {
	node := &clockRouter{sample: strings.Replace(clockSample, ",0.004,", ",0.04,", 1), tracking: trackingHeader}
	lab, folder := clockLab(t, node, trackingHeader)
	a := engine.Attempt{Number: 1}
	if err := lab.before(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	if err := lab.after(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	set := readClockAfter(t, folder, 1)
	if math.Abs(set.MaxCombinedMS-24) > 1e-9 || math.Abs(set.WindowBoundMS["edge-1"]-21) > 1e-9 || math.Abs(set.MaxWindowCombinedMS-24) > 1e-9 {
		t.Fatal(set)
	}
}

func TestWindowBoundTakesTheLargestChronyMaxErrorDuringTheRun(t *testing.T) {
	now := time.Now()
	routerLog := trackingHeader + trackingLine(now.Add(-time.Minute), "N", 0.090) + trackingLine(now, "N", 0.007) + trackingLine(now.Add(time.Minute), "N", 0.080)
	cloudLog := trackingHeader + trackingLine(now.Add(-time.Hour), "N", 0.070) + trackingLine(now, "N", 0.012)
	node := &clockRouter{sample: clockSample, tracking: routerLog}
	lab, folder := clockLab(t, node, cloudLog)
	a := engine.Attempt{Number: 1}
	if err := lab.before(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	if err := lab.after(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	set := readClockAfter(t, folder, 1)
	if math.Abs(set.WindowBoundMS["edge-1"]-7) > 1e-9 || math.Abs(set.WindowBoundMS["cloud"]-12) > 1e-9 || math.Abs(set.MaxWindowCombinedMS-19) > 1e-9 {
		t.Fatal(set)
	}
	var before clockSet
	data, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-before.json"))
	if err == nil {
		err = json.Unmarshal(data, &before)
	}
	if err != nil || before.WindowBoundMS != nil || strings.Contains(string(data), "MaxWindowCombinedMS") {
		t.Fatal("the reading before the run claims a window bound", string(data), err)
	}
	since := before.Hosts["cloud"].Start.Add(-time.Second).Unix()
	if node.lastLogRequest != fmt.Sprintf("clocklog %d", since) {
		t.Fatal(node.lastLogRequest, since)
	}
}

func TestUnsynchronisedClockDuringTheRunFailsTheAttempt(t *testing.T) {
	for _, host := range []string{"cloud", "edge-1"} {
		unsynchronised := trackingHeader + trackingLine(time.Now(), "?", 0.001)
		node := &clockRouter{sample: clockSample, tracking: trackingHeader}
		cloudLog := trackingHeader
		if host == "cloud" {
			cloudLog = unsynchronised
		} else {
			node.tracking = unsynchronised
		}
		lab, folder := clockLab(t, node, cloudLog)
		a := engine.Attempt{Number: 1}
		if err := lab.before(t.Context(), a); err != nil {
			t.Fatal(err)
		}
		if err := lab.after(t.Context(), a); err == nil || !strings.Contains(err.Error(), host) || !strings.Contains(err.Error(), "not synchronised") {
			t.Fatal(host, err)
		}
		if set := readClockAfter(t, folder, 1); set.Failure == "" {
			t.Fatal(host, "failure not recorded")
		}
	}
}

func TestMissingTrackingLogFailsTheAttempt(t *testing.T) {
	node := &clockRouter{sample: clockSample, tracking: trackingHeader}
	lab, _ := clockLab(t, node, trackingHeader)
	lab.ReadCloudTracking = func() (string, error) { return "", os.ErrNotExist }
	a := engine.Attempt{Number: 1}
	if err := lab.before(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	if err := lab.after(t.Context(), a); err == nil {
		t.Fatal("accepted a run without the Pi's tracking log")
	}
}

func TestWindowBoundNeedsTheReadingBeforeTheRun(t *testing.T) {
	set := clockSet{Hosts: map[string]clockReading{"cloud": {BoundMS: 1}, "edge-1": {BoundMS: 1}}}
	if err := set.boundWindow(map[string]clockReading{"cloud": {}}, map[string]string{}); err == nil || !strings.Contains(err.Error(), "edge-1") {
		t.Fatal(err)
	}
}

func TestReadTheCurrentChronyInvocationWithoutOpeningTheControlSocket(t *testing.T) {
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

func TestRejectedSourceStillReportsTheCombinedBound(t *testing.T) {
	set := clockSet{Hosts: map[string]clockReading{
		"cloud":  {BoundMS: 4},
		"edge-1": {Source: "10.10.0.10", BoundMS: 2},
		"edge-2": {Source: "other", BoundMS: 7},
	}}
	if err := set.check(nil); err == nil || set.MaxCombinedMS != 11 {
		t.Fatal(err, set)
	}
}
