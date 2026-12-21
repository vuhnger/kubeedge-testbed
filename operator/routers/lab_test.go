package routers_test

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
)

type router struct {
	root string
	name string
}

func newRouter(t *testing.T, name string) *router {
	t.Helper()
	r := &router{root: t.TempDir(), name: name}
	for file, contents := range map[string]string{
		"hostname": name + "\n",
		"boot_id":  "boot-1\n",
		"tcp":      "0: 0B000A0A:9352 0A000A0A:2710 01 00000000\n",
		"edgecore": `#!/bin/sh
echo restart >> restarts
cat edgecore-vmodule >> vmodules 2>/dev/null || :
if [ -f edgecore-logging ]; then touch logging; else rm -f logging; fi
echo "Websocket connect to cloud access successful" >> edgecore.log
`,
		"collector": `#!/bin/sh
if [ "$1" = start ]; then
 echo "recording $2" >> edgecore.log
 printf '{"run":"%s","node":"%s","seq":0,"ts":"2026-12-14T12:00:00.000Z","mono_ms":0}\n' "$2" "$(cat hostname)" > "collector-$2-$(cat hostname).jsonl"
fi`,
		"crictl":        "#!/bin/sh\necho mesh",
		"iptables-save": "#!/bin/sh\ncat nat-rules",
		"nat-rules":     "-A KUBE-PORTALS-CONTAINER -d 10.43.30.12/32 -p tcp -m tcp --dport 80 -j DNAT --to-destination 169.254.96.16:46755\n-A KUBE-PORTALS-HOST -d 10.43.30.12/32 -p tcp -m tcp --dport 80 -j DNAT --to-destination 169.254.96.16:46755\n",
		"readlink":      "#!/bin/sh\nif [ -e logging ]; then echo ./edgecore.log; else echo /dev/null; fi",
		"pidof":         "#!/bin/sh\n[ \"$1\" = edgecore ] && echo $(($(cat restarts 2>/dev/null | wc -l) + 1))",
		"sleep":         "#!/bin/sh\nexit 0",
		"df":            "#!/bin/sh\nif [ \"$2\" = /tmp ]; then printf 'Filesystem 1K-blocks Used Available Use%% Mounted on\\ntmpfs 2008580 %s 2008032 0%% /tmp\\n' \"$(cat tmp-used)\"; else exec /bin/df \"$@\"; fi",
		"tmp-used":      "548\n",
		"meminfo":       "MemTotal:        4017164 kB\nMemFree:         3152800 kB\nMemAvailable:    3744144 kB\n",
	} {
		if err := os.WriteFile(filepath.Join(r.root, file), []byte(contents), 0755); err != nil {
			t.Fatal(err)
		}
	}
	return r
}

func (r *router) Command(ctx context.Context, script string) (string, error) {
	data, err := r.execute(ctx, script)
	return strings.TrimSpace(string(data)), err
}

func (r *router) execute(ctx context.Context, script string) ([]byte, error) {
	wrapper, err := os.ReadFile("../../ansible/files/testbed-record")
	if err != nil {
		return nil, err
	}
	action := script
	script = strings.NewReplacer("/root/measure", ".", "/etc/init.d/", "./", "/proc/sys/kernel/random/", "./", "/proc/sys/kernel/", "./", "/proc/net/tcp", "./tcp", "/usr/bin/collector", "./collector", "/usr/bin/edgecore", "./edgecore", "/root/log/pods", "./pods", "/proc/meminfo", "./meminfo", "/root/scratch", "./scratch").Replace(string(wrapper))
	cmd := exec.CommandContext(ctx, "sh", "-c", script)
	cmd.Dir = r.root
	cmd.Env = append(os.Environ(), "SSH_ORIGINAL_COMMAND="+action, "PATH="+r.root+":"+os.Getenv("PATH"))
	output, err := cmd.CombinedOutput()
	if err != nil {
		return nil, fmt.Errorf("%s: %w: %s", action, err, output)
	}
	return output, nil
}

func (r *router) CopyRange(ctx context.Context, path string, offset, length int64, w io.Writer) error {
	data, err := r.execute(ctx, fmt.Sprintf("copy %s %d %d", path, offset, length))
	if err != nil {
		return err
	}
	_, err = w.Write(data)
	return err
}

func TestLab_Collect(t *testing.T) {
	t.Run("campaign copy", func(t *testing.T) {
		folder := t.TempDir()
		nodes := map[string]routers.Router{}
		for _, name := range []string{"edge-1", "edge-2", "edge-3"} {
			nodes[name] = newRouter(t, name)
		}
		spec := engine.Spec{Repetitions: 2, Record: []string{"edgecore", "resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
		lab := routers.NewLab(folder, "uid", spec.Record, nodes)
		runner := engine.Runner{Folder: folder, Lab: lab}
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Valid != 2 || status.Phase != "Done" {
			t.Fatalf("%+v %v", status, err)
		}
		for name, node := range nodes {
			restarts, err := os.ReadFile(filepath.Join(node.(*router).root, "restarts"))
			if err != nil || string(restarts) != "restart\nrestart\n" {
				t.Fatalf("%s: %q %v", name, restarts, err)
			}
			for _, run := range []string{"uid-1", "uid-2"} {
				log, err := os.ReadFile(filepath.Join(folder, run, "edgecore-"+name+".log"))
				if err != nil || string(log) != "recording "+run+"\n" {
					t.Fatalf("%s %s: %q %v", name, run, log, err)
				}
			}
		}
		rows, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", filepath.Join(folder, "campaign.duckdb"), "select count(*), count(distinct run), count(distinct node) from collector").CombinedOutput()
		if err != nil || strings.TrimSpace(string(rows)) != "6,2,3" {
			t.Fatalf("%s %v", rows, err)
		}
	})
	t.Run("edgehub", func(t *testing.T) {
		folder := t.TempDir()
		nodes := map[string]routers.Router{}
		for _, name := range []string{"edge-1", "edge-2", "edge-3"} {
			node := newRouter(t, name)
			capture := `#!/bin/sh
out=""
while [ "$#" -gt 1 ]; do
	if [ "$1" = -w ]; then out="$2"; fi
	shift
done
trap 'kill "$pid"; echo end >> "$out"; exit 0' TERM
/bin/sleep 3600 &
pid=$!
echo start > "$out"
wait
`
			if err := os.WriteFile(filepath.Join(node.root, "tcpdump"), []byte(capture), 0755); err != nil {
				t.Fatal(err)
			}
			nodes[name] = node
		}
		spec := engine.Spec{Repetitions: 2, Record: []string{"edgehub"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
		runner := engine.Runner{Folder: folder, Lab: routers.NewLab(folder, "uid", spec.Record, nodes)}
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Valid != 2 || status.Phase != "Done" {
			t.Fatalf("%+v %v", status, err)
		}
		for name, node := range nodes {
			root := node.(*router).root
			for _, run := range []string{"uid-1", "uid-2"} {
				for _, file := range []string{"capture-" + name + ".pcap", "sockets-" + name + ".log"} {
					if _, err := os.Stat(filepath.Join(folder, run, file+".verified")); err != nil {
						t.Fatalf("%s %s: %v", run, file, err)
					}
				}
				capture, err := os.ReadFile(filepath.Join(folder, run, "capture-"+name+".pcap"))
				if err != nil || string(capture) != "start\nend\n" {
					t.Fatalf("%s %s: %q %v", run, name, capture, err)
				}
			}
			vmodules, err := os.ReadFile(filepath.Join(root, "vmodules"))
			if err != nil || !strings.HasPrefix(string(vmodules), "edgehub=4,process=4,websocket=4\n") {
				t.Fatalf("%s: EdgeCore restarted without the vmodule: %q %v", name, vmodules, err)
			}
			left, _ := filepath.Glob(filepath.Join(root, "*-uid-*"))
			for _, path := range append(left, filepath.Join(root, "trace"), filepath.Join(root, "edgecore-vmodule")) {
				if _, err := os.Stat(path); !os.IsNotExist(err) {
					t.Fatalf("%s: left %s", name, filepath.Base(path))
				}
			}
		}
	})
	t.Run("mesh log", func(t *testing.T) {
		node := newRouter(t, "edge-1")
		dir := filepath.Join(node.root, "pods", "kubeedge_edgemesh-agent-a_1", "edgemesh-agent")
		if err := os.MkdirAll(dir, 0700); err != nil {
			t.Fatal(err)
		}
		future := time.Now().Add(time.Hour).UTC().Format(time.RFC3339Nano) + " stderr F I1218 1 loadbalancer.go:954] Dial legacy network between web-a - {tcp edge-1 10.244.1.6:8080}\n"
		if err := os.WriteFile(filepath.Join(dir, "0.log"), []byte("2026-12-01T00:00:00Z stderr F old\n"+future), 0600); err != nil {
			t.Fatal(err)
		}
		folder := t.TempDir()
		lab := routers.NewLab(folder, "uid", []string{"edgemesh"}, map[string]routers.Router{"edge-1": node})
		attempt := engine.Attempt{Number: 1}
		if err := lab.Start(t.Context(), attempt); err != nil {
			t.Fatal(err)
		}
		if err := lab.Collect(t.Context(), attempt); err != nil {
			t.Fatal(err)
		}
		mesh, err := os.ReadFile(filepath.Join(folder, "uid-1", "edgemesh-edge-1.log"))
		if err != nil || string(mesh) != future {
			t.Fatalf("mesh: %q %v", mesh, err)
		}
		if _, err := os.Stat(filepath.Join(folder, "uid-1", "edgemesh-edge-1.log.verified")); err != nil {
			t.Fatal(err)
		}
		if _, err := os.Stat(filepath.Join(node.root, "mesh-uid-1-edge-1.log")); !os.IsNotExist(err) {
			t.Fatal("mesh log left on router")
		}
	})
	t.Run("reboot", func(t *testing.T) {
		folder := t.TempDir()
		spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
		nodes := map[string]routers.Router{"edge-1": rebooting{newRouter(t, "edge-1")}}
		runner := engine.Runner{Folder: folder, Lab: routers.NewLab(folder, "uid", spec.Record, nodes)}
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Invalid != 1 || !strings.Contains(status.Cause, "boot") {
			t.Fatalf("%+v %v", status, err)
		}
		if _, err := os.Stat(filepath.Join(folder, "uid-1", "collector-uid-1-edge-1.jsonl")); err != nil {
			t.Fatal(err)
		}
	})
	t.Run("truncated file", func(t *testing.T) {
		folder := t.TempDir()
		spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
		node := newRouter(t, "edge-1")
		nodes := map[string]routers.Router{"edge-1": node}
		runner := engine.Runner{Folder: folder, Lab: routers.NewLab(folder, "uid", spec.Record, nodes), Report: func(status engine.Status) {
			if status.Phase == "Measuring" {
				if err := os.WriteFile(filepath.Join(node.root, "collector-uid-1-edge-1.jsonl"), []byte("{\"run\":\"uid-1\",\"seq\":1}\n"), 0600); err != nil {
					t.Fatal(err)
				}
			}
		}}
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Invalid != 1 || status.Valid != 0 || !strings.Contains(status.Cause, "sample") {
			t.Fatalf("%+v %v", status, err)
		}
	})
	t.Run("partial failure", func(t *testing.T) {
		folder := t.TempDir()
		bad := newRouter(t, "edge-2")
		nodes := map[string]routers.Router{"edge-1": newRouter(t, "edge-1"), "edge-2": bad}
		spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
		runner := engine.Runner{Folder: folder, Lab: routers.NewLab(folder, "uid", spec.Record, nodes), Report: func(s engine.Status) {
			if s.Phase == "Measuring" {
				if err := os.WriteFile(filepath.Join(bad.root, "collector-uid-1-edge-2.jsonl"), []byte("corrupt\n"), 0600); err != nil {
					t.Fatal(err)
				}
			}
		}}
		status, err := runner.Run(t.Context(), spec)
		if err != nil || status.Invalid != 1 {
			t.Fatalf("%+v %v", status, err)
		}
		rows, err := exec.Command("duckdb", "-no-agent", "-csv", "-noheader", filepath.Join(folder, "campaign.duckdb"), "select node from collector").CombinedOutput()
		if err != nil || strings.TrimSpace(string(rows)) != "edge-1" {
			t.Fatalf("%s %v", rows, err)
		}
	})
}

type rebooting struct{ *router }

func (r rebooting) Command(ctx context.Context, script string) (string, error) {
	if strings.HasPrefix(script, "stop ") {
		if err := os.WriteFile(filepath.Join(r.root, "boot_id"), []byte("boot-2"), 0600); err != nil {
			return "", err
		}
	}
	return r.router.Command(ctx, script)
}
func TestLab_Start(t *testing.T) {
	t.Run("stale log", func(t *testing.T) {
		node := newRouter(t, "edge-1")
		for name, data := range map[string]string{"edgecore": "#!/bin/sh\nexit 1\n", "edgecore.log": "Websocket connect to cloud access successful\n", "edgecore-logging": "uid\n"} {
			if err := os.WriteFile(filepath.Join(node.root, name), []byte(data), 0755); err != nil {
				t.Fatal(err)
			}
		}
		lab := routers.NewLab(t.TempDir(), "uid", []string{"edgecore"}, map[string]routers.Router{"edge-1": node})
		if err := lab.Start(t.Context(), engine.Attempt{Number: 1}); err == nil {
			t.Fatal("accepted stale log")
		}
	})
	t.Run("failed start", func(t *testing.T) {
		node := newRouter(t, "edge-1")
		if err := os.WriteFile(filepath.Join(node.root, "collector"), []byte("#!/bin/sh\nexit 1\n"), 0755); err != nil {
			t.Fatal(err)
		}
		folder := t.TempDir()
		spec := engine.Spec{Record: []string{"resources"}, Run: []engine.StepSpec{{Wait: "1ms"}}}
		lab := routers.NewLab(folder, "uid", spec.Record, map[string]routers.Router{"edge-1": node})
		status, err := (engine.Runner{Folder: folder, Lab: lab}).Run(t.Context(), spec)
		if err != nil || status.Phase != "Done" || status.Invalid != 1 {
			t.Fatalf("%+v %v", status, err)
		}
	})
}

func TestLab_Restart(t *testing.T) {
	const vmodule = "edgehub=4,process=4,websocket=4\n"
	cases := []struct {
		record             []string
		restarts, vmodules string
		logging            bool
	}{
		{record: []string{"clients"}, restarts: "restart\nrestart\n"},
		{record: []string{"edgecore"}, restarts: "restart\nrestart\nrestart\n", logging: true},
		{record: []string{"edgehub"}, restarts: "restart\nrestart\nrestart\n", vmodules: vmodule + vmodule + vmodule, logging: true},
	}
	for _, c := range cases {
		t.Run(c.record[0], func(t *testing.T) {
			nodes := map[string]routers.Router{}
			for _, name := range []string{"edge-1", "edge-2"} {
				nodes[name] = newRouter(t, name)
			}
			lab := routers.NewLab(t.TempDir(), "uid", c.record, nodes)
			for number := range 2 {
				if err := lab.Restart(t.Context(), engine.Attempt{Number: number + 1}); err != nil {
					t.Fatal(err)
				}
			}
			for name, node := range nodes {
				root := node.(*router).root
				restarts, err := os.ReadFile(filepath.Join(root, "restarts"))
				if err != nil || string(restarts) != c.restarts {
					t.Errorf("%s: restarts %q, want %q, %v", name, restarts, c.restarts, err)
				}
				if vmodules, _ := os.ReadFile(filepath.Join(root, "vmodules")); string(vmodules) != c.vmodules {
					t.Errorf("%s: vmodules %q, want %q", name, vmodules, c.vmodules)
				}
				if _, err := os.Stat(filepath.Join(root, "logging")); (err == nil) != c.logging {
					t.Errorf("%s: logging %v, want %v", name, err == nil, c.logging)
				}
			}
		})
	}
}

func TestCommands(t *testing.T) {
	node := newRouter(t, "edge-1")
	for _, command := range []string{"restart", "enable uid other", "enable uid trace extra"} {
		if _, err := node.Command(t.Context(), command); err == nil {
			t.Errorf("accepted %q", command)
		}
	}
}

func TestLab_Reset(t *testing.T) {
	t.Run("idle mesh", func(t *testing.T) {
		node := newRouter(t, "edge-1")
		for _, extra := range []string{"sidecar", "edgemesh-agent", "node-exporter"} {
			script := "#!/bin/sh\necho mesh\ncase \"$*\" in *--name*) exit 0;; esac\necho " + extra + "\n"
			if err := os.WriteFile(filepath.Join(node.root, "crictl"), []byte(script), 0755); err != nil {
				t.Fatal(err)
			}
			lab := routers.NewLab(t.TempDir(), "uid", []string{"resources"}, map[string]routers.Router{"edge-1": node})
			if err := lab.Reset(t.Context(), engine.Attempt{}); err == nil {
				t.Fatal("accepted extra " + extra)
			}
		}
	})
	t.Run("edge mesh rules", func(t *testing.T) {
		stale := "-A KUBE-PORTALS-CONTAINER -d 10.43.30.12/32 -p tcp -m tcp --dport 80 -j DNAT --to-destination 169.254.96.16:40001\n"
		cases := []struct {
			name, extraRules, iptablesSave, wantErr string
		}{
			{name: "accepts one rule per service"},
			{name: "rejects duplicate rules", extraRules: stale, wantErr: "10.43.30.12/32 tcp 80"},
			{name: "rejects unreadable rules", iptablesSave: "#!/bin/sh\necho cannot read the nat table >&2\nexit 1", wantErr: "cannot read the nat table"},
		}
		for _, c := range cases {
			t.Run(c.name, func(t *testing.T) {
				node := newRouter(t, "edge-1")
				rules, err := os.OpenFile(filepath.Join(node.root, "nat-rules"), os.O_APPEND|os.O_WRONLY, 0)
				if err != nil {
					t.Fatal(err)
				}
				_, err = rules.WriteString(c.extraRules)
				if err := errors.Join(err, rules.Close()); err != nil {
					t.Fatal(err)
				}
				if c.iptablesSave != "" {
					if err := os.WriteFile(filepath.Join(node.root, "iptables-save"), []byte(c.iptablesSave), 0755); err != nil {
						t.Fatal(err)
					}
				}
				lab := routers.NewLab(t.TempDir(), "uid", []string{"resources"}, map[string]routers.Router{"edge-1": node})
				err = lab.Reset(t.Context(), engine.Attempt{})
				if c.wantErr == "" {
					if err != nil {
						t.Fatalf("Reset() error = %v", err)
					}
					return
				}
				if err == nil || !strings.Contains(err.Error(), c.wantErr) {
					t.Fatalf("Reset() error = %v, want %q", err, c.wantErr)
				}
			})
		}
	})
	t.Run("leftovers", func(t *testing.T) {
		cases := []struct {
			name, file, data, wantErr string
		}{
			{name: "clean"},
			{name: "tmp", file: "tmp-used", data: "4097\n", wantErr: "/tmp holds 4097 KiB"},
			{name: "scratch", file: "scratch/probe", data: "x", wantErr: "scratch"},
			{name: "memory", file: "meminfo", data: "MemTotal:        4017164 kB\nMemAvailable:    3535100 kB\n", wantErr: "88% of memory"},
		}
		for _, c := range cases {
			t.Run(c.name, func(t *testing.T) {
				node := newRouter(t, "edge-1")
				if c.file != "" {
					path := filepath.Join(node.root, c.file)
					if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
						t.Fatal(err)
					}
					if err := os.WriteFile(path, []byte(c.data), 0600); err != nil {
						t.Fatal(err)
					}
				}
				lab := routers.NewLab(t.TempDir(), "uid", []string{"resources"}, map[string]routers.Router{"edge-1": node})
				err := lab.Reset(t.Context(), engine.Attempt{})
				if c.wantErr == "" {
					if err != nil {
						t.Fatalf("Reset() error = %v", err)
					}
					return
				}
				var halt engine.Unaccounted
				if !errors.As(err, &halt) || !strings.Contains(err.Error(), c.wantErr) {
					t.Fatalf("Reset() error = %v, want Unaccounted %q", err, c.wantErr)
				}
			})
		}
	})
}
