package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

const (
	defaultSampleInterval               = 5 * time.Second
	defaultProcRoot                     = "/host/proc"
	defaultSpoolPath                    = "/srv/testbed/metrics.ndjson"
	defaultSmallestReportedProcessBytes = 1024 * 1024
	nameForEverythingSmaller            = "everything smaller"
)

func main() {
	os.Exit(run())
}

func run() int {
	sampleInterval := flag.Duration("sample-interval", defaultSampleInterval, "time between samples")
	procRoot := flag.String("proc-root", defaultProcRoot, "path the host procfs is mounted at")
	spoolPath := flag.String("spool-path", defaultSpoolPath, "append-only file samples are written to")
	storagePath := flag.String(
		"storage-path",
		"",
		"filesystem to report size and free space for, defaults to the directory holding the spool",
	)
	smallestReportedProcess := flag.Int64(
		"smallest-reported-process-bytes",
		defaultSmallestReportedProcessBytes,
		"processes below this are summed into one entry instead of reported on their own",
	)
	flag.Parse()

	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))

	nodeName, err := requiredEnvironmentVariable("NODE_NAME")
	if err != nil {
		logger.Error("missing configuration", "error", err)
		return 1
	}

	environment, err := requiredEnvironmentVariable("TESTBED_ENVIRONMENT")
	if err != nil {
		logger.Error("missing configuration", "error", err)
		return 1
	}

	spool, err := OpenSpool(*spoolPath)
	if err != nil {
		logger.Error("cannot open spool", "error", err, "path", *spoolPath)
		return 1
	}
	defer func() {
		if closeErr := spool.Close(); closeErr != nil {
			logger.Error("the spool did not close cleanly, samples may be missing", "error", closeErr)
		}
	}()

	context, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	measured := storagePathOrSpoolDirectory(*storagePath, *spoolPath)

	logger.Info("collector started",
		"node", nodeName,
		"environment", environment,
		"interval", sampleInterval.String(),
		"spool", *spoolPath,
		"storage", measured,
	)

	probe := NodeProbe{
		Proc:        ProcFilesystem{Root: *procRoot},
		Storage:     StatfsProbe{},
		StoragePath: measured,
		Processes: ProcessProbe{
			Root:                     *procRoot,
			SmallestReportedBytes:    uint64(*smallestReportedProcess),
			NameForEverythingSmaller: nameForEverythingSmaller,
			PageSizeBytes:            uint64(os.Getpagesize()),
		},
	}

	if err := collectUntilStopped(context, probe, spool, collectorSettings{
		NodeName:       nodeName,
		Environment:    environment,
		SampleInterval: *sampleInterval,
		Logger:         logger,
	}); err != nil {
		logger.Error("collector stopped", "error", err)
		return 1
	}

	return 0
}

type collectorSettings struct {
	NodeName       string
	Environment    string
	SampleInterval time.Duration
	Logger         *slog.Logger
}

func storagePathOrSpoolDirectory(storagePath string, spoolPath string) string {
	if storagePath != "" {
		return storagePath
	}
	return filepath.Dir(spoolPath)
}

func collectUntilStopped(
	ctx context.Context,
	sampler NodeProbe,
	spool *Spool,
	settings collectorSettings,
) error {
	ticker := time.NewTicker(settings.SampleInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			settings.Logger.Info("collector shutting down")
			return nil
		case now := <-ticker.C:
			sample, err := sampler.Sample(settings.NodeName, settings.Environment, now)
			if err != nil {
				settings.Logger.Error("sampling failed", "error", err)
				continue
			}
			if err := spool.Append(sample); err != nil {
				settings.Logger.Error("writing sample failed", "error", err)
			}
		}
	}
}

func requiredEnvironmentVariable(name string) (string, error) {
	value := os.Getenv(name)
	if value == "" {
		return "", fmt.Errorf("environment variable %s must be set", name)
	}
	return value, nil
}
