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
10.10.0.10,54,35,858,-0.001,0.077,-0.000000014,0.000041187
10.10.0.10,0A0A000A,123,10.10.0.11,0A0A000B,Normal,4,Server,3,4,16,-26,0.000000015,0.003,0.0005,8D5F3514,,1797264600.000000000,0.000020000,0.002000000,0.000100000,0.000100000,0.00,111,111,1111,No,No,Daemon,Kernel,100,100,100,100,0,100,0,0`

const piTracking = `boot-pi
99
8D5F3514,141.95.53.20,3,1797271168.219226534,-0.000000041,-0.000778618,0.000725917,7.893,0.000,0.022,0.042700678,0.003601284,64.9,Normal
^,*,141.95.53.20,2,10,377,1658,-0.002573016,-0.003351634,0.025217008
141.95.53.20,12,8,5000,0.001,0.050,-0.000002000,0.000400000`

const edgeReadingFrom14December = `boot-edge-1
1406
0A0A000A,10.10.0.10,4,1797272812.669065245,-0.000002848,-0.000001765,0.000004764,-28.406,0.000,0.051,0.044283792,0.002551956,16.1,Normal
^,*,10.10.0.10,3,4,377,14,-0.000024308,-0.000026073,0.025821574
10.10.0.10,54,35,858,-0.001,0.077,-0.000000014,0.000041187
10.10.0.10,0A0A000A,123,10.10.0.11,0A0A000B,Normal,4,Server,3,4,16,-26,0.000000015,0.042709,0.003601,8D5F3514,,1797271168.219226533,0.000026073,0.001731382,0.000000134,0.000100547,0.00,111,111,1111,No,No,Daemon,Kernel,1406,1404,1404,1345,0,1404,0,0`

const slowPeerDelay = ",0.000020000,0.030000000,"

func TestClockAllowanceAndSynchronisation(t *testing.T) {
	r, err := parseClock(clockSample)
	if err != nil || math.Abs(r.BoundMS-3) > 0.000001 || !r.HasHop || math.Abs(r.HopBoundMS-1.515) > 0.000001 {
		t.Fatal(r, err)
	}
	for _, input := range []string{"", strings.Replace(clockSample, "Normal", "Not synchronised", 1), strings.Replace(clockSample, "-0.000250000", "NaN", 1), strings.Replace(clockSample, ",54,", ",3,", 1), strings.Replace(clockSample, ",*,", ",?,", 1), strings.Replace(clockSample, ",0.004,", ",-0.04,", 1), strings.Replace(clockSample, ",0.002000000,", ",-0.002,", 1), strings.Replace(clockSample, ",0.000100000,0.000100000,", ",NaN,0.000100000,", 1), strings.Replace(clockSample, ",377,11,", ",377,-11,", 1)} {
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
			bad.HopBoundMS = 10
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
	node.sample = strings.Replace(clockSample, ",0.000020000,0.002000000,", slowPeerDelay, 1)
	ctx, stop := context.WithCancel(t.Context())
	stop()
	if err := lab.before(ctx, a); err == nil {
		t.Fatal("accepted excessive peer delay")
	}
	raw, err := os.ReadFile(filepath.Join(folder, "uid-1", "clock-wait-0001.json"))
	if err != nil || !strings.Contains(string(raw), "router-to-Pi clock bound") {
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
		"edge-1": {Source: "10.10.0.10", HasHop: true, HopBoundMS: 2},
		"edge-2": {Source: "other", HasHop: true, HopBoundMS: 11},
	}}
	if err := set.check(nil, true); err == nil || !set.OverLimit || set.MaxHopBoundMS != 11 {
		t.Fatal(err, set)
	}
}

func TestOnlyTheHopBoundCanBeFlaggedInCalibration(t *testing.T) {
	node := &clockRouter{sample: strings.Replace(clockSample, ",0.000020000,0.002000000,", slowPeerDelay, 1)}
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

func TestHopBoundLeavesOutThePisDistanceToTheInternet(t *testing.T) {
	cloud, err := parseClock(piTracking)
	if err != nil || cloud.HasHop || cloud.BoundMS < 20 {
		t.Fatal(cloud, err)
	}
	edge, err := parseClock(edgeReadingFrom14December)
	if err != nil || edge.BoundMS < 20 {
		t.Fatal(edge, err)
	}
	want := 1000 * (0.000002848 + 0.001731382/2 + 0.000000134 + 15e-6*14)
	if math.Abs(edge.HopBoundMS-want) > 0.000001 {
		t.Fatal(edge.HopBoundMS, want)
	}
	set := clockSet{Hosts: map[string]clockReading{"cloud": cloud, "edge-1": edge}}
	if err := set.check(nil, false); err != nil || set.OverLimit || set.MaxHopBoundMS != edge.HopBoundMS {
		t.Fatal(err, set)
	}
}

func TestRouterWithoutItsHopToThePiIsRejected(t *testing.T) {
	cloud, err := parseClock(piTracking)
	if err != nil {
		t.Fatal(err)
	}
	withoutHop := clockSample[:strings.LastIndex(clockSample, "\n")]
	edge, err := parseClock(withoutHop)
	if err != nil || edge.HasHop {
		t.Fatal(edge, err)
	}
	set := clockSet{Hosts: map[string]clockReading{"cloud": cloud, "edge-1": edge}}
	if err := set.check(nil, true); err == nil || !strings.Contains(err.Error(), "edge-1") {
		t.Fatal("router without a hop measurement admitted", err)
	}
}

func TestHopBoundGrowsWithTheLengthOfTheRun(t *testing.T) {
	r, err := parseClock(clockSample)
	if err != nil {
		t.Fatal(err)
	}
	before := r
	before.HopBoundMS = 8.7
	previous := map[string]clockReading{"cloud": r, "edge-1": before}
	short := clockSet{Hosts: map[string]clockReading{"cloud": r, "edge-1": r}, Elapsed: 60 * time.Second}
	if err := short.check(previous, false); err != nil || math.Abs(short.MaxHopBoundMS-9.6) > 0.000001 {
		t.Fatal(err, short.MaxHopBoundMS)
	}
	long := clockSet{Hosts: map[string]clockReading{"cloud": r, "edge-1": r}, Elapsed: 120 * time.Second}
	if err := long.check(previous, false); err == nil || !long.OverLimit || math.Abs(long.MaxHopBoundMS-10.5) > 0.000001 {
		t.Fatal("a run long enough to exceed the bound was admitted", err, long.MaxHopBoundMS)
	}
}
