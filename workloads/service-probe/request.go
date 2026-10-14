package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	requestFileName        = "request"
	requestLineCount       = 3
	requestLineRunID       = 0
	requestLineProfile     = 1
	requestLineDurationSec = 2
)

var safeRunID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)

type RunRequest struct {
	RunID    string
	Profile  string
	Duration time.Duration
}

func ParseRequest(content string) (RunRequest, error) {
	lines := strings.Split(strings.TrimRight(content, "\n"), "\n")
	if len(lines) != requestLineCount {
		return RunRequest{}, fmt.Errorf("expected %d lines (run id, profile, duration seconds), got %d", requestLineCount, len(lines))
	}
	runID := strings.TrimSpace(lines[requestLineRunID])
	if !safeRunID.MatchString(runID) {
		return RunRequest{}, fmt.Errorf("run id %q is not a plain file name", runID)
	}
	profile := strings.TrimSpace(lines[requestLineProfile])
	if profile == "" {
		return RunRequest{}, errors.New("profile is empty")
	}
	seconds, err := strconv.Atoi(strings.TrimSpace(lines[requestLineDurationSec]))
	if err != nil || seconds <= 0 {
		return RunRequest{}, fmt.Errorf("duration %q is not a positive number of seconds", lines[requestLineDurationSec])
	}
	return RunRequest{RunID: runID, Profile: profile, Duration: time.Duration(seconds) * time.Second}, nil
}

// Service-probe for the file containing the run id, profile etc.
func WatchForRequests(
	ctx context.Context,
	directory string,
	poll time.Duration,
	logger *slog.Logger,
	handle func(context.Context, RunRequest) error,
) error {
	ticker := time.NewTicker(poll)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
			if err := serveOneRequestIfPresent(ctx, directory, logger, handle); err != nil {
				return err
			}
		}
	}
}

func serveOneRequestIfPresent(ctx context.Context, directory string, logger *slog.Logger, handle func(context.Context, RunRequest) error) error {
	requestPath := filepath.Join(directory, requestFileName)
	content, err := os.ReadFile(requestPath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	var request RunRequest
	if err == nil {
		request, err = ParseRequest(string(content))
	}
	if removeErr := os.Remove(requestPath); removeErr != nil && !errors.Is(removeErr, os.ErrNotExist) {
		return fmt.Errorf("removing request file: %w", removeErr)
	}
	if err != nil {
		logger.Error("ignoring malformed request", "error", err)
		return nil
	}

	logger.Info("starting run", "run", request.RunID, "profile", request.Profile, "duration", request.Duration.String())
	if err := handle(ctx, request); err != nil {
		logger.Error("run failed", "run", request.RunID, "error", err)
		return nil
	}

	logger.Info("finished run", "run", request.RunID)
	return nil
}
