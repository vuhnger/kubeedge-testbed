package main

import (
	"context"
	"encoding/binary"
	"io"
	"log/slog"
	"net"
	"sync"
	"testing"
	"time"
)

var fixedOrigin = time.Date(2026, time.September, 7, 10, 0, 0, 0, time.UTC)

type steppingClock struct {
	guard   sync.Mutex
	current time.Time
	step    time.Duration
}

func newSteppingClock(startedAt time.Time) *steppingClock {
	return &steppingClock{current: startedAt, step: time.Millisecond}
}

func (clock *steppingClock) now() time.Time {
	clock.guard.Lock()
	defer clock.guard.Unlock()
	observed := clock.current
	clock.current = clock.current.Add(clock.step)
	clock.step += time.Millisecond
	return observed
}

func (clock *steppingClock) since(earlier time.Time) time.Duration {
	clock.guard.Lock()
	defer clock.guard.Unlock()
	return clock.current.Sub(earlier)
}

func (clock *steppingClock) Clock() Clock {
	return Clock{Now: clock.now, Since: clock.since, Origin: fixedOrigin}
}

func fixedClock(at time.Time) Clock {
	return Clock{
		Now:    func() time.Time { return at },
		Since:  at.Sub,
		Origin: fixedOrigin,
	}
}

type memoryRecorder struct {
	guard   sync.Mutex
	records []any
}

func (recorder *memoryRecorder) Append(record any) error {
	recorder.guard.Lock()
	defer recorder.guard.Unlock()
	recorder.records = append(recorder.records, record)
	return nil
}

func (recorder *memoryRecorder) probeRecords() []ProbeRecord {
	recorder.guard.Lock()
	defer recorder.guard.Unlock()
	records := make([]ProbeRecord, 0, len(recorder.records))
	for _, record := range recorder.records {
		if probe, isProbe := record.(ProbeRecord); isProbe {
			records = append(records, probe)
		}
	}
	return records
}

func quietLogger() *slog.Logger {
	return slog.New(slog.NewTextHandler(io.Discard, nil))
}

func resolveTo(addresses ...string) ResolveFunc {
	return func(context.Context, string) ([]string, error) {
		return addresses, nil
	}
}

func resolveUntilTheDeadline(context.Context, string) ([]string, error) {
	return nil, context.DeadlineExceeded
}

func resolveBlockingUntilCancelled(ctx context.Context, _ string) ([]string, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

func listenOnLoopback(t *testing.T) net.Listener {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("cannot listen on the loopback interface: %v", err)
	}
	return listener
}

func loopbackEchoServer(t *testing.T, identity Identity) net.Listener {
	t.Helper()
	listener := listenOnLoopback(t)
	server := EchoServer{
		Identity:      identity,
		Clock:         SystemClock(),
		MaxConcurrent: 4,
		ReplyDeadline: time.Second,
		Logger:        quietLogger(),
	}
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	go func() { _ = server.Serve(ctx, listener) }()
	return listener
}

func waitFor(t *testing.T, what string, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if condition() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("gave up waiting for %s", what)
}

const (
	dnsHeaderBytes     = 12
	dnsQuestionTrailer = 4
	dnsTypeA           = 1
	dnsFlagsAnswer     = 0x8180
	dnsAnswerTTL       = 60
)

type recordingDNSServer struct {
	conn     net.PacketConn
	guard    sync.Mutex
	queries  int
	answerIP net.IP
}

func startRecordingDNSServer(t *testing.T, answerIP net.IP) *recordingDNSServer {
	t.Helper()
	conn, err := (&net.ListenConfig{}).ListenPacket(context.Background(), "udp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("cannot open a udp socket on the loopback interface: %v", err)
	}
	server := &recordingDNSServer{conn: conn, answerIP: answerIP}
	go server.serve()
	t.Cleanup(func() { _ = conn.Close() })
	return server
}

func (server *recordingDNSServer) address() string {
	return server.conn.LocalAddr().String()
}

func (server *recordingDNSServer) queriesSeen() int {
	server.guard.Lock()
	defer server.guard.Unlock()
	return server.queries
}

func (server *recordingDNSServer) serve() {
	buffer := make([]byte, 512)
	for {
		length, from, err := server.conn.ReadFrom(buffer)
		if err != nil {
			return
		}
		server.guard.Lock()
		server.queries++
		server.guard.Unlock()
		response := answerFor(buffer[:length], server.answerIP)
		if response != nil {
			_, _ = server.conn.WriteTo(response, from)
		}
	}
}

func answerFor(query []byte, answerIP net.IP) []byte {
	if len(query) < dnsHeaderBytes {
		return nil
	}
	nameEnd := dnsHeaderBytes
	for nameEnd < len(query) && query[nameEnd] != 0 {
		nameEnd += int(query[nameEnd]) + 1
	}
	questionEnd := nameEnd + 1 + dnsQuestionTrailer
	if questionEnd > len(query) {
		return nil
	}
	questionType := binary.BigEndian.Uint16(query[nameEnd+1:])

	response := make([]byte, 0, questionEnd+16)
	response = append(response, query[:questionEnd]...)
	binary.BigEndian.PutUint16(response[2:], dnsFlagsAnswer)
	binary.BigEndian.PutUint16(response[6:], 0)
	binary.BigEndian.PutUint16(response[8:], 0)
	binary.BigEndian.PutUint16(response[10:], 0)
	if questionType != dnsTypeA {
		return response
	}

	binary.BigEndian.PutUint16(response[6:], 1)
	response = append(response, 0xC0, dnsHeaderBytes)
	response = binary.BigEndian.AppendUint16(response, dnsTypeA)
	response = binary.BigEndian.AppendUint16(response, 1)
	response = binary.BigEndian.AppendUint32(response, dnsAnswerTTL)
	response = binary.BigEndian.AppendUint16(response, net.IPv4len)
	return append(response, answerIP.To4()...)
}
