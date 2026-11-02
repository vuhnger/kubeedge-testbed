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
	name := ""
	if len(os.Args) > 1 {
		name = os.Args[1]
	}
	command, node := commands[name], os.Getenv("NODE_NAME")
	if command == nil || (node == "" && name != "echo") {
		logger.Error("usage: service-probe probe|echo|state|collect, with NODE_NAME set except for echo")
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	if err := command(ctx, logger, node); err != nil {
		logger.Error(name+" stopped", "error", err)
		stop()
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

func millis(duration time.Duration) float64 {
	return float64(duration.Nanoseconds()) / float64(time.Millisecond)
}
