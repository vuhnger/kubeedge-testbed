package routers

import (
	"context"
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
	if err := (&clockSet{Hosts: readings}).check(nil, false); err != nil {
		t.Fatal(err)
	}
	for _, problem := range []string{"daemon", "boot", "skew", "bound", "source"} {
		bad := r
		switch problem {
		case "daemon":
			bad.Daemon = "124"
		case "boot":
			bad.Boot = "reboot"
		case "skew":
			bad.OffsetMS += 11
		case "bound":
			bad.BoundMS = 7
		case "source":
			bad.Source = "other"
		}
		if err := (&clockSet{Hosts: map[string]clockReading{"cloud": r, "edge-1": bad}}).check(readings, false); err == nil {
			t.Fatal(problem)
		}
	}
	if err := compareElapsed(time.Second, 1051*time.Millisecond, 50*time.Millisecond); err == nil {
		t.Fatal("missed step")
	}
}

type clockRouter struct {
	Router
	sample string
}

func (c *clockRouter) Command(context.Context, string) (string, error) { return c.sample, nil }

func TestClockCheckKeepsARejectedReadingAndReusesPostRunEvidence(t *testing.T) {
	node := &clockRouter{sample: clockSample}
	folder := t.TempDir()
	lab := NewLab(folder, "uid", nil, map[string]Router{"edge-1": node})
	lab.ReadClock = func(context.Context) (string, error) { return clockSample, nil }
	a := engine.Attempt{Number: 1}
	node.sample = strings.Replace(clockSample, ",0.004,", ",0.04,", 1)
	ctx, stop := context.WithCancel(t.Context())
	stop()
	if err := lab.before(ctx, a); err == nil {
		t.Fatal("accepted excessive root delay")
	}
	raw, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-wait-0001.json"))
	if err != nil || !strings.Contains(string(raw), "combined clock allowance") {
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

func TestRejectedSourceStillReportsTheWorstBound(t *testing.T) {
	set := clockSet{Hosts: map[string]clockReading{
		"cloud":  {BoundMS: 4},
		"edge-1": {Source: "10.10.0.10", BoundMS: 2},
		"edge-2": {Source: "other", BoundMS: 7},
	}}
	if err := set.check(nil, true); err == nil || !set.OverLimit || set.MaxCombinedMS != 11 {
		t.Fatal(err, set)
	}
}

func TestOnlyTheCombinedBoundCanBeFlaggedInCalibration(t *testing.T) {
	node := &clockRouter{sample: strings.Replace(clockSample, ",0.004,", ",0.04,", 1)}
	folder := t.TempDir()
	lab := NewLab(folder, "uid", nil, map[string]Router{"edge-1": node})
	lab.ReadClock = func(context.Context) (string, error) { return clockSample, nil }
	lab.CalibrationOnly = true
	a := engine.Attempt{Number: 1}
	if err := lab.before(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	if err := lab.after(t.Context(), a); err != nil {
		t.Fatal(err)
	}
	for _, when := range []string{"before", "after"} {
		data, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-"+when+".json"))
		if err != nil || !strings.Contains(string(data), `"OverLimit":true`) {
			t.Fatal(string(data), err)
		}
	}
	node.sample = strings.Replace(node.sample, "Normal", "Not synchronised", 1)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := lab.before(ctx, engine.Attempt{Number: 2}); err == nil {
		t.Fatal("unsynchronised host admitted")
	}
}
