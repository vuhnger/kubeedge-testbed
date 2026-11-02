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

const probeKeys = ".kind .nodeName .sentAt .monotonicMillis .dns .dns.latencyMillis .dns.error .connect .connect.latencyMillis .connect.error .response .response.latencyMillis .response.error .response.responder .response.responder.podName .response.responder.podIP .response.responder.nodeName .outcome"

func listen(t *testing.T) net.Listener {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	return listener
}

func startEcho(t *testing.T) (address string) {
	t.Helper()
	listener := listen(t)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	go func() { _ = serveEcho(ctx, listener, Identity{"pod-1", "10.1.1.1", "node-1"}) }()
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

func TestAttemptSucceeds(t *testing.T) {
	record := testProber(startEcho(t), nil).attempt(context.Background(), 7)
	if record.Outcome != "success" || record.Response.Responder != (Identity{"pod-1", "10.1.1.1", "node-1"}) {
		t.Fatalf("record %+v", record)
	}
	assertKeys(t, record, probeKeys)
}

func TestAttemptRejectsReplyForAnotherSequence(t *testing.T) {
	listener := listen(t)
	t.Cleanup(func() { _ = listener.Close() })
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer func() { _ = conn.Close() }()
		_, _ = bufio.NewReader(conn).ReadString('\n')
		_, _ = conn.Write([]byte(`{"podName":"p","podIP":"i","nodeName":"n","request":{"runId":"run-1","sequence":99}}` + "\n"))
	}()
	record := testProber(listener.Addr().String(), nil).attempt(context.Background(), 1)
	if record.Outcome != "failure" || !strings.Contains(record.Response.Error, "malformed response") {
		t.Fatalf("record %+v", record)
	}
}

func TestSkippedTicksAreRecorded(t *testing.T) {
	p := testProber("127.0.0.1:1", func(ctx context.Context, _ string) ([]string, error) {
		<-ctx.Done()
		return nil, ctx.Err()
	})
	p.deadline, p.interval, p.maxInFlight = 300*time.Millisecond, 10*time.Millisecond, 1
	path := filepath.Join(t.TempDir(), "run.ndjson")
	spool, err := OpenSpool(path)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	if err := p.run(ctx, spool); err != nil {
		t.Fatal(err)
	}
	spool.Close()
	raw, _ := os.ReadFile(path)
	if !strings.Contains(string(raw), `"outcome":"skipped"`) {
		t.Fatalf("spool %q", raw)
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
	p.interval, p.maxInFlight = 10*time.Millisecond, 4
	path := filepath.Join(t.TempDir(), "run.ndjson")
	spool, err := OpenSpool(path)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Millisecond)
	defer cancel()
	if err := p.run(ctx, spool); err != nil {
		t.Fatal(err)
	}
	spool.Close()
	raw, _ := os.ReadFile(path)
	if !strings.Contains(string(raw), `"outcome":"success"`) || strings.Contains(string(raw), "context canceled") {
		t.Fatalf("spool %q", raw)
	}
}
