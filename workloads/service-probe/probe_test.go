package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

var quiet = slog.New(slog.NewTextHandler(io.Discard, nil))

const probeKeys = ".kind .runId .nodeName .sequence .sentAt .monotonicMillis .transport .target .target.name .target.port .target.dnsServer .dns .dns.addresses .dns.latencyMillis .dns.errorClass .dns.error .connect .connect.address .connect.latencyMillis .connect.errorClass .connect.error .response .response.latencyMillis .response.errorClass .response.error .response.responder .response.responder.podName .response.responder.podIP .response.responder.nodeName .totalLatencyMillis .outcome .failedPhase .errorClass"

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
	return prober{resolve: resolve, target: Target{Name: "echo.test", Port: portNumber}, runID: "run-1", node: "node-1", deadline: time.Second}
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
	if record.FailedPhase != "response" || record.ErrorClass != "malformed-response" {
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
	if err := p.run(context.Background(), spool, 100*time.Millisecond); err != nil {
		t.Fatal(err)
	}
	spool.Close()
	raw, _ := os.ReadFile(path)
	lines := strings.Split(strings.TrimSpace(string(raw)), "\n")
	var highest int64
	for _, line := range lines {
		var record ProbeRecord
		_ = json.Unmarshal([]byte(line), &record)
		highest = max(highest, record.Sequence)
	}
	if !strings.Contains(string(raw), `"outcome":"skipped"`) || int(highest) != len(lines) {
		t.Fatalf("%d records, highest sequence %d", len(lines), highest)
	}
}

func TestClassifyError(t *testing.T) {
	for want, err := range map[string]error{
		"malformed-response": errors.Join(errMalformed, errors.New("x")),
		"nxdomain":           &net.DNSError{IsNotFound: true},
		"timeout":            context.DeadlineExceeded,
		"servfail":           &net.DNSError{},
		"refused":            syscall.ECONNREFUSED,
		"other":              errors.New("x"),
	} {
		if got := classifyError(err); got != want {
			t.Errorf("%v classified %q, want %q", err, got, want)
		}
	}
}

func TestParseRequest(t *testing.T) {
	runID, duration, err := parseRequest("run-1\nconstant\n5\n")
	if err != nil || runID != "run-1" || duration != 5*time.Second {
		t.Fatalf("got %q %v %v", runID, duration, err)
	}
	for _, bad := range []string{"../x\nconstant\n5\n", "r\nburst\n5\n", "r\nconstant\n0\n", "r\nconstant\n"} {
		if _, _, err := parseRequest(bad); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func TestServeRequest(t *testing.T) {
	dir := t.TempDir()
	request := filepath.Join(dir, "request")
	p := testProber("127.0.0.1:1", func(context.Context, string) ([]string, error) { return nil, errors.New("down") })
	p.interval, p.maxInFlight = 10*time.Millisecond, 4
	_ = os.WriteFile(request, []byte("bad\n"), 0o644)
	if err := serveRequest(context.Background(), p, dir, quiet); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(request); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("a malformed request must be removed")
	}
	_ = os.WriteFile(request, []byte("run-2\nconstant\n1\n"), 0o644)
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	_ = serveRequest(ctx, p, dir, quiet)
	if raw, _ := os.ReadFile(filepath.Join(dir, "run-2.ndjson")); !strings.Contains(string(raw), `"runId":"run-2"`) {
		t.Fatalf("spool %q", raw)
	}
}
