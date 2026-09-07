package main

import (
	"bytes"
	"context"
	"flag"
	"net"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

var updateGolden = flag.Bool("update-golden", false, "rewrite the golden spools under testdata/spool")

const (
	goldenProbeSpool       = "testdata/spool/probe.ndjson"
	goldenConvergenceSpool = "testdata/spool/convergence.ndjson"
	missingProcRoot        = "testdata/no-such-proc"
)

func compareWithGolden(t *testing.T, goldenPath string, written []byte) {
	t.Helper()
	if *updateGolden {
		if err := os.WriteFile(goldenPath, written, 0o644); err != nil {
			t.Fatal(err)
		}
		return
	}
	expected, err := os.ReadFile(goldenPath)
	if err != nil {
		t.Fatalf("no golden file, run go test -update-golden: %v", err)
	}
	if !bytes.Equal(expected, written) {
		t.Fatalf("%s no longer matches what the module writes; the python ingest reads this contract, so either the change is wrong or the ingest needs the same change\n--- golden\n%s--- written\n%s", goldenPath, expected, written)
	}
}

func spoolInTempDir(t *testing.T) (*Spool, string) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "spool.ndjson")
	spool, err := OpenSpool(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = spool.Close() })
	return spool, path
}

func dialAnsweredBy(server EchoServer) DialFunc {
	return func(context.Context, string, string) (net.Conn, error) {
		client, backend := net.Pipe()
		go server.answer(backend)
		return client, nil
	}
}

func dialClosingImmediately(context.Context, string, string) (net.Conn, error) {
	client, backend := net.Pipe()
	go func() {
		_, _ = readOneLine(backend)
		_ = backend.Close()
	}()
	return client, nil
}

func dialRefused(context.Context, string, string) (net.Conn, error) {
	return nil, &net.OpError{Op: "dial", Net: "tcp", Err: os.NewSyscallError("connect", syscall.ECONNREFUSED)}
}

func TestTheProbeSpoolMatchesTheGoldenFile(t *testing.T) {
	clock := newSteppingClock(fixedOrigin.Add(5 * time.Second))
	backend := EchoServer{
		Identity:      Identity{PodName: "echo-7c9d8b6f4-abcde", PodIP: "10.244.2.5", NodeName: "exp-edge-2"},
		Clock:         fixedClock(fixedOrigin.Add(5 * time.Second)),
		ReplyDeadline: time.Second,
		Logger:        quietLogger(),
	}
	prober := Prober{
		Resolve:  resolveTo("10.96.0.5"),
		Dial:     dialAnsweredBy(backend),
		Clock:    clock.Clock(),
		Target:   Target{Name: "echo.testbed-system.svc.cluster.local", Port: 5003, DNSServer: "169.254.96.16:53"},
		Deadline: time.Second,
		RunID:    "run-2026-09-07T10-00-00Z",
		NodeName: "exp-edge-1",
		PodName:  "probe-5d7c9f8b4-xk2pq",
	}
	spool, path := spoolInTempDir(t)
	ctx := context.Background()

	records := []ProbeRecord{prober.Attempt(ctx, 1)}
	prober.Dial = dialRefused
	records = append(records, prober.Attempt(ctx, 2))
	prober.Resolve = resolveUntilTheDeadline
	records = append(records, prober.Attempt(ctx, 3))
	records = append(records, prober.Skipped(4))
	prober.Resolve = func(context.Context, string) ([]string, error) {
		return nil, &net.DNSError{Err: "no such host", Name: "echo.testbed-system.svc.cluster.local.", IsNotFound: true}
	}
	records = append(records, prober.Attempt(ctx, 5))
	prober.Resolve = resolveTo("10.96.0.5")
	prober.Dial = dialClosingImmediately
	records = append(records, prober.Attempt(ctx, 6))

	for _, record := range records {
		if err := spool.Append(record); err != nil {
			t.Fatal(err)
		}
	}
	written, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	compareWithGolden(t, goldenProbeSpool, written)
}

func TestTheConvergenceSpoolMatchesTheGoldenFile(t *testing.T) {
	clock := newSteppingClock(fixedOrigin.Add(5 * time.Second))
	settings := StateSettings{
		NodeName:    "exp-edge-1",
		Environment: "exp",
		Service:     ServiceView{Namespace: "testbed-system", Name: "echo", Port: 5003},
		Clock:       clock.Clock(),
		Logger:      quietLogger(),
	}
	metaServer := metaServerWithFixture(t)
	schedules := []LayerSchedule{
		{Layer: DNSLayer{Resolve: resolveTo("10.96.0.5"), Host: "echo.testbed-system.svc.cluster.local"}, Deadline: time.Second},
		{Layer: endpointsLayerFor(metaServer, "echo", time.Second), Deadline: 3 * time.Second},
		{Layer: MeshLayer{ProcRoot: testProcRoot, TunnelPort: 20006}, Deadline: time.Second},
		{Layer: ConntrackLayer{ProcRoot: testProcRoot, ServicePorts: []int{5001, 5002, 5003}, MaxEntries: 10000}, Deadline: time.Second},
		{Layer: DNSLayer{Resolve: resolveUntilTheDeadline, Host: "echo.testbed-system.svc.cluster.local"}, Deadline: time.Second},
		{Layer: endpointsLayerFor(metaServer, "nobody", time.Second), Deadline: 3 * time.Second},
		{Layer: ConntrackLayer{ProcRoot: missingProcRoot, ServicePorts: []int{5003}, MaxEntries: 10000}, Deadline: time.Second},
	}
	spool, path := spoolInTempDir(t)

	for _, schedule := range schedules {
		record := SampleLayer(context.Background(), schedule, settings)
		if err := spool.Append(record); err != nil {
			t.Fatal(err)
		}
	}
	written, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	compareWithGolden(t, goldenConvergenceSpool, written)
}
