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

func TestAMalformedRequestIsRemovedAndSkippedAndTheWatcherKeepsGoing(t *testing.T) {
	directory := t.TempDir()
	var handled sync.Mutex
	var seen []RunRequest
	handle := func(_ context.Context, request RunRequest) error {
		handled.Lock()
		defer handled.Unlock()
		seen = append(seen, request)
		if request.RunID == "run-fails" {
			return errors.New("spool became unwritable")
		}
		return nil
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	watching := make(chan error, 1)
	go func() { watching <- WatchForRequests(ctx, directory, 5*time.Millisecond, quietLogger(), handle) }()

	requestPath := filepath.Join(directory, requestFileName)
	submit := func(content string) {
		t.Helper()
		if err := os.WriteFile(requestPath, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
		waitFor(t, "the request to be picked up", func() bool {
			_, err := os.Stat(requestPath)
			return errors.Is(err, os.ErrNotExist)
		})
	}
	submit("run-bad\nconstant\nnot-a-number\n")
	submit("run-good\nconstant\n30\n")
	submit("run-fails\nconstant\n30\n")
	submit("run-after\nconstant\n30\n")

	waitFor(t, "the last request to reach the handler", func() bool {
		handled.Lock()
		defer handled.Unlock()
		return len(seen) == 3
	})
	handled.Lock()
	if seen[0].RunID != "run-good" || seen[1].RunID != "run-fails" || seen[2].RunID != "run-after" {
		t.Fatalf("the malformed request must not reach the handler and a failed run must not stop the watcher, got %+v", seen)
	}
	handled.Unlock()

	cancel()
	if err := <-watching; err != nil {
		t.Fatalf("a cancelled watcher must stop cleanly: %v", err)
	}
}
