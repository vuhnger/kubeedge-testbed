package main

import (
	"context"
	"encoding/json"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

const (
	namespace        = "testbed-system"
	service          = "echo"
	port             = 5003
	dnsServer        = "169.254.96.16:53"
	procRoot         = "/host/proc"
	spoolDir         = "/srv/testbed"
	stateSpoolPath   = "/srv/testbed/convergence.ndjson"
	collectSpoolPath = "/srv/testbed/metrics.ndjson"
)

var started = time.Now()

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	commands := map[string]func(context.Context, *slog.Logger, string) error{
		"probe": runProbe, "echo": runEcho, "state": runState, "collect": runCollect,
	}
	var command func(context.Context, *slog.Logger, string) error
	if len(os.Args) > 1 {
		command = commands[os.Args[1]]
	}
	node := os.Getenv("NODE_NAME")
	if command == nil || (node == "" && os.Args[1] != "echo") {
		logger.Error("usage: service-probe probe|echo|state|collect, with NODE_NAME set except for echo")
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	err := command(ctx, logger, node)
	stop()
	if err != nil {
		logger.Error(os.Args[1]+" stopped", "error", err)
		os.Exit(1)
	}
}

func openSpool(path string) (*os.File, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return nil, err
	}
	return os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
}

func appendRecord(spool *os.File, record any) error {
	line, err := json.Marshal(record)
	if err != nil {
		return err
	}
	if _, err := spool.Write(append(line, '\n')); err != nil {
		return err
	}
	return spool.Sync()
}

func every(ctx context.Context, interval time.Duration, fn func()) {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			fn()
		}
	}
}

func runCollect(ctx context.Context, logger *slog.Logger, node string) error {
	spool, err := openSpool(collectSpoolPath)
	if err != nil {
		return err
	}
	defer func() { _ = spool.Close() }()
	every(ctx, 5*time.Second, func() {
		sample, err := takeSample(procRoot, spoolDir, node, time.Now())
		if err == nil {
			err = appendRecord(spool, sample)
		}
		if err != nil {
			logger.Error("collecting a sample failed", "error", err)
		}
	})
	return nil
}

func millis(duration time.Duration) float64 {
	return float64(duration.Nanoseconds()) / float64(time.Millisecond)
}
