package main

import (
	"bufio"
	"context"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func listen(t *testing.T) net.Listener {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	return listener
}

func startEcho(t *testing.T) string {
	t.Helper()
	listener := listen(t)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	go func() { _ = serveEcho(ctx, listener, Identity{"pod-1", "10.1.1.1"}) }()
	return listener.Addr().String()
}

func testProber(address string, resolve func(context.Context, string) ([]string, error)) prober {
	host, portText, _ := net.SplitHostPort(address)
	portNumber, _ := strconv.Atoi(portText)
	if resolve == nil {
		resolve = func(context.Context, string) ([]string, error) { return []string{host}, nil }
	}
	return prober{resolve: resolve, host: "echo.test", port: portNumber, runID: "run-1", node: "node-1", deadline: time.Second}
}

func runFor(t *testing.T, p prober, duration time.Duration) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "run.ndjson")
	spool, err := openSpool(path)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), duration)
	defer cancel()
	if err := p.run(ctx, spool); err != nil {
		t.Fatal(err)
	}
	_ = spool.Close()
	raw, _ := os.ReadFile(path)
	return string(raw)
}

func TestAttemptSucceeds(t *testing.T) {
	record := testProber(startEcho(t), nil).attempt(context.Background(), 7)
	record.SentAt, record.MonotonicMillis = time.Time{}, 0
	record.DNS.LatencyMillis, record.Connect.LatencyMillis, record.Response.LatencyMillis = 0, 0, 0
	assertJSON(t, record, `{"kind":"probe","nodeName":"node-1","sentAt":"0001-01-01T00:00:00Z","monotonicMillis":0,"dns":{"latencyMillis":0,"error":""},"connect":{"latencyMillis":0,"error":""},`+
		`"response":{"latencyMillis":0,"error":"","responder":{"podName":"pod-1","podIP":"10.1.1.1"}},"outcome":"success"}`)
}

func TestAttemptRejectsReplyForAnotherSequence(t *testing.T) {
	listener := listen(t)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer func() { _ = conn.Close() }()
		_, _ = bufio.NewReader(conn).ReadString('\n')
		_, _ = conn.Write([]byte(`{"podName":"p","podIP":"i","request":{"runId":"run-1","sequence":99}}` + "\n"))
	}()
	record := testProber(listener.Addr().String(), nil).attempt(context.Background(), 1)
	if record.Outcome != "failure" || !strings.Contains(record.Response.Error, "malformed response") {
		t.Fatalf("record %+v", record)
	}
}

func TestStoppingLetsTheAttemptsInFlightFinishWithTheirRealOutcome(t *testing.T) {
	p := testProber(startEcho(t), func(ctx context.Context, _ string) ([]string, error) {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(100 * time.Millisecond):
			return []string{"127.0.0.1"}, nil
		}
	})
	p.interval = 10 * time.Millisecond
	if raw := runFor(t, p, 30*time.Millisecond); !strings.Contains(raw, `"outcome":"success"`) || strings.Contains(raw, "context canceled") {
		t.Fatalf("spool %q", raw)
	}
}

func TestAWriteFailureStopsTheProbeWithAnError(t *testing.T) {
	spool, err := openSpool(filepath.Join(t.TempDir(), "run.ndjson"))
	if err != nil {
		t.Fatal(err)
	}
	_ = spool.Close()
	p := testProber(startEcho(t), nil)
	p.interval = 10 * time.Millisecond
	if err := p.run(context.Background(), spool); err == nil || !strings.Contains(err.Error(), "writing a probe record") {
		t.Fatalf("err %v", err)
	}
}
