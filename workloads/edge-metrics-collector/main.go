package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

const (
	sampleInterval = 5 * time.Second
	procRoot       = "/host/proc"
	spoolPath      = "/srv/testbed/metrics.ndjson"
)

func main() {
	os.Exit(run())
}

func run() int {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))

	nodeName := os.Getenv("NODE_NAME")
	if nodeName == "" {
		logger.Error("missing configuration", "error", fmt.Errorf("environment variable NODE_NAME must be set"))
		return 1
	}

	spool, err := OpenSpool(spoolPath)
	if err != nil {
		logger.Error("cannot open spool", "error", err, "path", spoolPath)
		return 1
	}
	defer func() {
		if closeErr := spool.Close(); closeErr != nil {
			logger.Error("the spool did not close cleanly, samples may be missing", "error", closeErr)
		}
	}()

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	logger.Info("collector started", "node", nodeName, "interval", sampleInterval.String(), "spool", spoolPath)

	collectUntilStopped(ctx, spool, nodeName, procRoot, filepath.Dir(spoolPath), logger)
	return 0
}

func collectUntilStopped(ctx context.Context, spool *Spool, nodeName string, procRoot string, storagePath string, logger *slog.Logger) {
	ticker := time.NewTicker(sampleInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			logger.Info("collector shutting down")
			return
		case now := <-ticker.C:
			sample, err := takeSample(procRoot, storagePath, nodeName, now)
			if err != nil {
				logger.Error("sampling failed", "error", err)
				continue
			}
			if err := spool.Append(sample); err != nil {
				logger.Error("writing sample failed", "error", err)
			}
		}
	}
}
