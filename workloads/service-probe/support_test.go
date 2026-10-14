package main

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func quietLogger() *slog.Logger {
	return slog.New(slog.NewTextHandler(io.Discard, nil))
}

func resolveTo(addresses ...string) ResolveFunc {
	return func(context.Context, string) ([]string, error) {
		return addresses, nil
	}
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

func loopbackEchoServer(t *testing.T, identity Identity, maxConcurrent int) net.Listener {
	t.Helper()
	listener := listenOnLoopback(t)
	server := EchoServer{
		Identity:      identity,
		MaxConcurrent: maxConcurrent,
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

func openTestSpool(t *testing.T) (*Spool, string) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "spool.ndjson")
	spool, err := OpenSpool(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = spool.Close() })
	return spool, path
}

func readSpool(t *testing.T, path string) []map[string]any {
	t.Helper()
	file, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	var records []map[string]any
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		var record map[string]any
		if err := json.Unmarshal(scanner.Bytes(), &record); err != nil {
			t.Fatalf("spool line %q is not json: %v", scanner.Text(), err)
		}
		records = append(records, record)
	}
	return records
}

func keyPaths(value any, prefix string, into map[string]bool) {
	switch typed := value.(type) {
	case map[string]any:
		for key, child := range typed {
			keyPaths(child, prefix+"."+key, into)
		}
	case []any:
		if len(typed) == 0 {
			into[prefix+"[]"] = true
		}
		for _, child := range typed {
			keyPaths(child, prefix+"[]", into)
		}
	default:
		into[prefix] = true
	}
}
