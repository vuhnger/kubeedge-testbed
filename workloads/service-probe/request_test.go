package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func TestARequestFollowsTheMgenThreeLineProtocol(t *testing.T) {
	request, err := ParseRequest("run-2026-09-07\nconstant\n120\n")
	if err != nil {
		t.Fatalf("a well formed request was rejected: %v", err)
	}
	if request.RunID != "run-2026-09-07" || request.Profile != "constant" || request.Duration != 120*time.Second {
		t.Fatalf("parsed %+v, so the run would use the wrong id, profile or length", request)
	}
}

func TestARunIdThatIsAPathIsRefused(t *testing.T) {
	if _, err := ParseRequest("../escape\nconstant\n10\n"); err == nil {
		t.Fatal("a run id with a path separator would write the spool outside the directory")
	}
}

func fileExists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

func TestAMalformedRequestWritesAnErrorFileAndKeepsWatching(t *testing.T) {
	directory := t.TempDir()
	var handled sync.Mutex
	var seen []RunRequest
	handle := func(_ context.Context, request RunRequest) error {
		handled.Lock()
		defer handled.Unlock()
		seen = append(seen, request)
		return nil
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	watching := make(chan error, 1)
	go func() { watching <- WatchForRequests(ctx, directory, 5*time.Millisecond, quietLogger(), handle) }()

	requestPath := filepath.Join(directory, requestFileName)
	if err := os.WriteFile(requestPath, []byte("run-bad\nconstant\nnot-a-number\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the error file", func() bool { return fileExists(filepath.Join(directory, "run-bad.error")) })
	if fileExists(requestPath) {
		t.Fatal("the malformed request must be removed or it would be retried forever")
	}

	if err := os.WriteFile(requestPath, []byte("run-good\nconstant\n30\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the completed file", func() bool { return fileExists(filepath.Join(directory, completedFileName)) })

	completed, _ := os.ReadFile(filepath.Join(directory, completedFileName))
	if string(completed) != "run-good\n" {
		t.Fatalf("completed names %q, so the orchestrator would wait for the wrong run", completed)
	}
	handled.Lock()
	defer handled.Unlock()
	if len(seen) != 1 || seen[0].RunID != "run-good" {
		t.Fatalf("the malformed request must not reach the handler and the good one must, got %+v", seen)
	}

	cancel()
	if err := <-watching; err != nil {
		t.Fatalf("a cancelled watcher must stop cleanly: %v", err)
	}
}

func TestARunThatFailsMidwayWritesItsErrorFileNotCompleted(t *testing.T) {
	directory := t.TempDir()
	handle := func(context.Context, RunRequest) error { return errors.New("spool became unwritable") }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = WatchForRequests(ctx, directory, 5*time.Millisecond, quietLogger(), handle) }()

	if err := os.WriteFile(filepath.Join(directory, requestFileName), []byte("run-7\nconstant\n30\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the error file", func() bool { return fileExists(filepath.Join(directory, "run-7.error")) })
	if fileExists(filepath.Join(directory, completedFileName)) {
		t.Fatal("a failed run reported as completed would be ingested as if it measured something")
	}
}
