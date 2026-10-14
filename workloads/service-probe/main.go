package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"os/signal"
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

var (
	errMalformed = errors.New("malformed response")
	started      = time.Now()
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	commands := map[string]func(context.Context, *slog.Logger) error{
		"probe": runProbe, "echo": runEcho, "state": runState, "collect": runCollect,
	}
	var command func(context.Context, *slog.Logger) error
	if len(os.Args) > 1 {
		command = commands[os.Args[1]]
	}
	if command == nil {
		logger.Error("usage: service-probe probe|echo|state|collect")
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	err := command(ctx, logger)
	stop()
	if err != nil {
		logger.Error(os.Args[1]+" stopped", "error", err)
		os.Exit(1)
	}
}

func requireEnv(names ...string) ([]string, error) {
	values := make([]string, len(names))
	for i, name := range names {
		if values[i] = os.Getenv(name); values[i] == "" {
			return nil, fmt.Errorf("environment variable %s must be set", name)
		}
	}
	return values, nil
}

func every(ctx context.Context, interval time.Duration, fn func() error) error {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
			if err := fn(); err != nil {
				return err
			}
		}
	}
}

func runCollect(ctx context.Context, logger *slog.Logger) error {
	env, err := requireEnv("NODE_NAME")
	if err != nil {
		return err
	}
	spool, err := OpenSpool(collectSpoolPath)
	if err != nil {
		return err
	}
	defer spool.Close()
	return every(ctx, 5*time.Second, func() error {
		sample, err := takeSample(procRoot, spoolDir, env[0], time.Now())
		if err == nil {
			err = spool.Append(sample)
		}
		if err != nil {
			logger.Error("collecting a sample failed", "error", err)
		}
		return nil
	})
}

func millis(duration time.Duration) float64 {
	return float64(duration.Nanoseconds()) / float64(time.Millisecond)
}

func classifyError(err error) string {
	var dnsError *net.DNSError
	var networkError net.Error
	isDNSError := errors.As(err, &dnsError)
	switch {
	case errors.Is(err, errMalformed):
		return "malformed-response"
	case isDNSError && dnsError.IsNotFound:
		return "nxdomain"
	case errors.As(err, &networkError) && networkError.Timeout():
		return "timeout"
	case isDNSError:
		return "servfail"
	case errors.Is(err, syscall.ECONNREFUSED):
		return "refused"
	case errors.Is(err, io.EOF), errors.Is(err, syscall.ECONNRESET):
		return "closed-early"
	}
	return "other"
}
