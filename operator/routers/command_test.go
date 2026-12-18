package routers_test

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestTestbedRecord(t *testing.T) {
	t.Run("rejected commands", func(t *testing.T) {
		for _, command := range []string{"warm web invalid", "evict all", "absent foo bar", "warm other 123", "id", "inventory; id", "copy ../../etc/passwd 0 1", "copy edgecore -1 2", "boot extra", "start collector/../foo", "inventory\nboot", "start", "stop fake", "remove edgecore", "describe edgecore 5x", "clocklog", "clocklog 12x", "clocklog 1 2", "clocklog -1", "clocklog 012"} {
			cmd := exec.Command("sh", "../../ansible/files/testbed-record")
			cmd.Env = append(os.Environ(), "SSH_ORIGINAL_COMMAND="+command)
			if err := cmd.Run(); err == nil || cmd.ProcessState.ExitCode() != 2 {
				t.Errorf("unexpected result for %q: %v", command, err)
			}
		}
	})
	t.Run("logging offline", func(t *testing.T) {
		node := newRouter(t, "edge-1")
		if _, err := node.Command(t.Context(), "enable uid"); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(node.root, "tcp"), nil, 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := node.Command(t.Context(), "disable uid"); err != nil {
			t.Fatal(err)
		}
		stopping := filepath.Join(node.root, "edgecore-logging-stopping")
		if err := os.WriteFile(stopping, []byte("uid"), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := node.Command(t.Context(), "disable uid"); err != nil {
			t.Fatal(err)
		}
		restarts, err := os.ReadFile(filepath.Join(node.root, "restarts"))
		if err != nil || string(restarts) != "restart\nrestart\n" {
			t.Fatalf("unexpected restarts %q, %v", restarts, err)
		}
		if _, err := os.Stat(stopping); !os.IsNotExist(err) {
			t.Fatal("left a stopping marker")
		}
	})
	t.Run("cold check", func(t *testing.T) {
		r := newRouter(t, "edge-1")
		script := `#!/bin/sh
case "$3" in
 content) cat content ;;
 snapshots) cat snapshots ;;
 *) exit 1 ;;
esac`
		if err := os.WriteFile(filepath.Join(r.root, "ctr"), []byte(script), 0755); err != nil {
			t.Fatal(err)
		}
		digest := strings.Repeat("a", 64)
		command := "absent " + digest + " " + digest + " " + digest
		for _, dirty := range []string{"", "snapshots", "content"} {
			for _, name := range []string{"snapshots", "content"} {
				listing := ""
				if dirty == name {
					listing = "sha256:" + digest + "\n"
				}
				if err := os.WriteFile(filepath.Join(r.root, name), []byte(listing), 0600); err != nil {
					t.Fatal(err)
				}
			}
			ctx, cancel := context.WithTimeout(t.Context(), 350*time.Millisecond)
			_, err := r.Command(ctx, command)
			cancel()
			if (err == nil) != (dirty == "") {
				t.Errorf("remaining %s: %v", dirty, err)
			}
		}
	})
}
