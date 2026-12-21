package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
	"io"
	"k8s.io/apimachinery/pkg/util/yaml"
	"os"
	"os/exec"
	"path/filepath"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
	"strings"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	"github.com/vuhnger/kubeedge-testbed/operator/rollout"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/util/wait"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/tools/clientcmd"
	"sigs.k8s.io/controller-runtime/pkg/client"
)

func rolloutCampaign(t *testing.T) *unstructured.Unstructured {
	t.Helper()
	file, err := os.Open("../experiments/rollout-pilot/campaign.yaml")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	obj := &unstructured.Unstructured{}
	if err := yaml.NewYAMLOrJSONDecoder(file, 4096).Decode(obj); err != nil {
		t.Fatal(err)
	}
	return obj
}

type k3dRouter string

func (r k3dRouter) log(ctx context.Context, id string) ([]byte, error) {
	return exec.CommandContext(ctx, "docker", "exec", string(r), "cat", fmt.Sprintf("/root/measure/client/%s-%s.jsonl", id, r)).Output()
}
func (r k3dRouter) Command(ctx context.Context, cmd string) (string, error) {
	fields := strings.Fields(cmd)
	switch fields[0] {
	case "ready", "clean", "remove":
		return "", nil
	case "boot":
		return "boot", nil
	case "inventory":
		return string(r) + " boot", nil
	case "describe":
		data, err := r.log(ctx, fields[1])
		return fmt.Sprintf("%d %x", len(data), sha256.Sum256(data)), err
	default:
		return "", fmt.Errorf("unexpected command %s", cmd)
	}
}
func (r k3dRouter) CopyRange(ctx context.Context, id string, start, length int64, out io.Writer) error {
	data, err := r.log(ctx, id)
	if err != nil {
		return err
	}
	if start != 0 || length != int64(len(data)) {
		return fmt.Errorf("log changed: %s", id)
	}
	_, err = out.Write(data)
	return err
}

func shortCampaign(t *testing.T) *unstructured.Unstructured {
	t.Helper()
	obj := rolloutCampaign(t)
	spec := obj.Object["spec"].(map[string]any)
	spec["record"] = []any{"api", "clients"}
	spec["repetitions"] = int64(1)
	spec["rest"] = "0s"
	spec["replaceInvalid"] = false
	spec["stepTimeout"] = "90s"
	steps := spec["run"].([]any)
	steps[2] = map[string]any{"wait": "3s"}
	steps[4] = map[string]any{"waitUntil": map[string]any{"condition": "converged", "then": "3s", "limit": "2m"}}
	return obj
}

func TestK3dRollout(t *testing.T) {
	cluster := os.Getenv("TEST_CLUSTER")
	if cluster == "" {
		t.Skip("run operator/tests/k3d")
	}
	path := os.Getenv("KUBECONFIG")
	raw, err := clientcmd.LoadFromFile(path)
	if err != nil || raw.CurrentContext != "k3d-"+cluster {
		t.Fatal("expected isolated cluster", err)
	}
	ctrl.SetLogger(zap.New())
	cfg, err := clientcmd.BuildConfigFromFlags("", path)
	if err != nil {
		t.Fatal(err)
	}
	api, err := client.New(cfg, client.Options{})
	if err != nil {
		t.Fatal(err)
	}
	cfg.Impersonate.UserName = "system:serviceaccount:testbed:operator"
	kube, err := kubernetes.NewForConfig(cfg)
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(t.Context())
	defer stop()
	var nodes []string
	for i := range 3 {
		nodes = append(nodes, fmt.Sprintf("k3d-%s-agent-%d", cluster, i))
	}
	edges := map[string]routers.Router{}
	for _, node := range nodes {
		edges[node] = k3dRouter(node)
	}
	folder := t.TempDir()
	done := make(chan error, 1)
	go func() {
		done <- serve(ctx, cfg, folder, func(dir, uid string, spec engine.Spec) engine.Lab {
			return &rollout.Lab{Lab: routers.NewLab(dir, uid, spec.Record, edges), Nodes: nodes, Spec: spec, Folder: dir, UID: uid, ManifestDir: "../manifests", API: kube,
				Resolve: func(ctx context.Context, tag string) (registry.Image, error) {
					return registry.Image{Reference: strings.Replace(tag, "registry.cloud:5000", "test.invalid/"+cluster, 1)}, nil
				},
				Prepare: func(context.Context, engine.Attempt, map[string]registry.Image) error { return nil }}
		})
	}()
	obj := shortCampaign(t)
	if err := api.Create(ctx, obj); err != nil {
		t.Fatal(err)
	}
	err = wait.PollUntilContextTimeout(ctx, time.Second, 6*time.Minute, true, func(ctx context.Context) (bool, error) {
		select {
		case err := <-done:
			return false, fmt.Errorf("operator stopped: %v", err)
		default:
		}
		if err := api.Get(ctx, client.ObjectKeyFromObject(obj), obj); err != nil {
			return false, err
		}
		return phase(obj) == "Done" || phase(obj) == "Blocked", nil
	})
	valid, _, _ := unstructured.NestedInt64(obj.Object, "status", "valid")
	if err != nil || valid != 2 {
		t.Fatalf("%v: %v", err, obj.Object["status"])
	}
	stop()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	checkRollouts(t, folder, obj, nodes)
}

func checkRollouts(t *testing.T, folder string, obj *unstructured.Unstructured, nodes []string) {
	t.Helper()
	for attempt := 1; attempt <= 2; attempt++ {
		path := filepath.Join(folder, obj.GetName()+"-"+string(obj.GetUID()), fmt.Sprintf("%s-%d", obj.GetUID(), attempt), "convergence.json")
		data, err := os.ReadFile(path)
		var result struct{ First map[string]time.Time }
		if err != nil || json.Unmarshal(data, &result) != nil || len(result.First) != len(nodes) {
			t.Errorf("attempt %d did not converge: %s %v", attempt, data, err)
		}
	}
	database := filepath.Join(folder, obj.GetName()+"-"+string(obj.GetUID()), "campaign.duckdb")
	query := `SELECT (FROM attempts SELECT count(*) WHERE valid), (FROM counts SELECT count(*) WHERE slots=completed AND dropped=0 AND missed=0), (FROM (SELECT run,client FROM requests WHERE outcome='answer' GROUP BY ALL HAVING count(DISTINCT version)=2) SELECT count(*)), (FROM switches SELECT count(*)),(FROM api SELECT count(DISTINCT source));`
	rows, err := exec.CommandContext(t.Context(), "duckdb", "-no-agent", "-csv", "-noheader", database, query).CombinedOutput()
	if err != nil || strings.TrimSpace(string(rows)) != "2,6,6,18,3" {
		diagnostics, _ := exec.CommandContext(t.Context(), "duckdb", "-no-agent", "-csv", database, "SELECT * FROM counts ORDER BY run, client;").CombinedOutput()
		t.Fatalf("expected two runs, six complete logs, six switches between versions, eighteen pairs and three API streams: %s %v\n%s", rows, err, diagnostics)
	}
}
