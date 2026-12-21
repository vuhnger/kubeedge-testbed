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
		for _, command := range []string{"warm web invalid", "evict all", "absent foo bar", "warm other 123", "id", "inventory; id", "copy ../../etc/passwd 0 1", "copy edgecore -1 2", "boot extra", "clean extra", "start collector/../foo", "inventory\nboot", "start", "stop fake", "remove edgecore", "describe edgecore 5x", "clocklog", "clocklog 12x", "clocklog 1 2", "clocklog -1", "clocklog 012", "meshlog uid-1", "meshlog uid-1 2026121809", "meshlog x 20261218091256", "meshlog uid-1 20261218091256 1", "describe mesh-x 0"} {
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
	t.Run("mesh log missing", func(t *testing.T) {
		r := newRouter(t, "edge-1")
		if _, err := r.Command(t.Context(), "meshlog uid-1 20261218091256"); err == nil {
			t.Fatal("collected without EdgeMesh logs")
		}
		if paths, _ := filepath.Glob(filepath.Join(r.root, "mesh-*")); len(paths) > 0 {
			t.Fatal(paths)
		}
	})
	t.Run("mesh log", func(t *testing.T) {
		r := newRouter(t, "edge-1")
		dir := filepath.Join(r.root, "pods", "kubeedge_edgemesh-agent-a_1", "edgemesh-agent")
		if err := os.MkdirAll(dir, 0700); err != nil {
			t.Fatal(err)
		}
		before := "2026-12-18T09:12:55.9Z stderr F I1218 09:12:55.9 1 loadbalancer.go:966] Dial libp2p network between web-a - {tcp edge-2 10.244.2.5:8080}\n"
		rotated := "2026-12-18T09:12:56.1Z stderr F E1218 09:12:56.1 1 loadbalancer.go:920] \"Dial failed\" err=\"refused\" endpoint:=\"edge-1:web-b:10.244.1.5:8080\"\n"
		current := "2026-12-18T09:13:01.2Z stderr F I1218 09:13:01.2 1 loadbalancer.go:954] Dial legacy network between web-c - {tcp edge-1 10.244.1.6:8080}\n"
		archive := exec.Command("sh", "-c", "printf '%s' \"$0\" | gzip > 0.log.20261218-091300.gz", before+rotated)
		archive.Dir = dir
		if out, err := archive.CombinedOutput(); err != nil {
			t.Fatal(string(out), err)
		}
		if err := os.WriteFile(filepath.Join(dir, "0.log"), []byte(current), 0600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "0.log.20261218-080000.gz"), []byte("not gzip"), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := r.Command(t.Context(), "meshlog uid-1 20261218091256"); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "0.log"), []byte(current+current), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := r.Command(t.Context(), "meshlog uid-1 20261218091256"); err != nil {
			t.Fatal(err)
		}
		log, err := os.ReadFile(filepath.Join(r.root, "mesh-uid-1-edge-1.log"))
		if err != nil || string(log) != rotated+current {
			t.Fatalf("mesh log %q: %v", log, err)
		}
		if _, err := r.Command(t.Context(), "remove mesh-uid-1"); err != nil {
			t.Fatal(err)
		}
		if _, err := os.Stat(filepath.Join(r.root, "mesh-uid-1-edge-1.log")); !os.IsNotExist(err) {
			t.Fatal("kept the mesh log after remove")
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
