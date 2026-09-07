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
	completedFileName      = "completed"
	errorFileSuffix        = ".error"
	errorFileForNoRunID    = "request" + errorFileSuffix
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

type RequestHandler func(ctx context.Context, request RunRequest) error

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
		return RunRequest{RunID: runID}, errors.New("profile is empty")
	}
	seconds, err := strconv.Atoi(strings.TrimSpace(lines[requestLineDurationSec]))
	if err != nil || seconds <= 0 {
		return RunRequest{RunID: runID}, fmt.Errorf("duration %q is not a positive number of seconds", lines[requestLineDurationSec])
	}
	return RunRequest{RunID: runID, Profile: profile, Duration: time.Duration(seconds) * time.Second}, nil
}

func ReadRequest(path string) (RunRequest, error) {
	content, err := os.ReadFile(path)
	if err != nil {
		return RunRequest{}, err
	}
	return ParseRequest(string(content))
}

func WatchForRequests(
	ctx context.Context,
	directory string,
	poll time.Duration,
	logger *slog.Logger,
	handle RequestHandler,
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

func serveOneRequestIfPresent(ctx context.Context, directory string, logger *slog.Logger, handle RequestHandler) error {
	requestPath := filepath.Join(directory, requestFileName)
	request, err := ReadRequest(requestPath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if removeErr := os.Remove(requestPath); removeErr != nil && !errors.Is(removeErr, os.ErrNotExist) {
		return fmt.Errorf("removing request file: %w", removeErr)
	}
	if err != nil {
		logger.Error("ignoring malformed request", "error", err)
		return writeErrorFile(directory, request.RunID, err)
	}

	logger.Info("starting run", "run", request.RunID, "profile", request.Profile, "duration", request.Duration.String())
	if err := handle(ctx, request); err != nil {
		logger.Error("run failed", "run", request.RunID, "error", err)
		return writeErrorFile(directory, request.RunID, err)
	}

	logger.Info("finished run", "run", request.RunID)
	return writeCompletedFile(directory, request.RunID)
}

func writeErrorFile(directory string, runID string, cause error) error {
	name := errorFileForNoRunID
	if runID != "" {
		name = runID + errorFileSuffix
	}
	if err := os.WriteFile(filepath.Join(directory, name), []byte(cause.Error()+"\n"), 0o644); err != nil {
		return fmt.Errorf("writing %s: %w", name, err)
	}
	return nil
}

func writeCompletedFile(directory string, runID string) error {
	if err := os.WriteFile(filepath.Join(directory, completedFileName), []byte(runID+"\n"), 0o644); err != nil {
		return fmt.Errorf("writing %s: %w", completedFileName, err)
	}
	return nil
}
