package main

import (
	"context"
	"encoding/json"
	"fmt"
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

func rolloutCampaign() *unstructured.Unstructured {
	obj := idle("rollout")
	obj.Object["spec"] = map[string]any{
		"record": []any{"api", "clients"},
		"shared": map[string]any{"configMap": "web-service"},
		"variants": []any{
			map[string]any{"name": "deployment", "workload": map[string]any{"configMap": "web-deployment"}},
			map[string]any{"name": "daemonset", "workload": map[string]any{"configMap": "web-daemonset"}},
		},
		"images": map[string]any{"present": []any{registry.Old, registry.Client}, "absent": []any{registry.Next}},
		"run": []any{
			map[string]any{"deploy": map[string]any{}},
			map[string]any{"startClients": map[string]any{"image": registry.Client, "interval": "100ms", "deadline": "2s"}},
			map[string]any{"wait": "3s"},
			map[string]any{"patchImage": map[string]any{"container": "web", "image": registry.Next}},
			map[string]any{"waitUntil": map[string]any{"condition": "converged", "then": "3s", "limit": "2m"}},
		},
		"stepTimeout": "90s",
	}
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
	folder := t.TempDir()
	done := make(chan error, 1)
	go func() {
		done <- serve(ctx, cfg, folder, func(dir, uid string, spec engine.Spec) engine.Lab {
			return &rollout.Lab{Lab: standInLab{}, Nodes: nodes, Spec: spec, Folder: dir, UID: uid, ManifestDir: "../manifests", API: kube,
				Resolve: func(ctx context.Context, tag string) (registry.Image, error) {
					return registry.Image{Reference: strings.Replace(tag, "registry.cloud:5000", "test.invalid/"+cluster, 1)}, nil
				},
				Prepare: func(context.Context, engine.Attempt, map[string]registry.Image) error { return nil }}
		})
	}()
	obj := rolloutCampaign()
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
		path := filepath.Join(folder, "rollout-"+string(obj.GetUID()), fmt.Sprintf("%s-%d", obj.GetUID(), attempt), "convergence.json")
		data, err := os.ReadFile(path)
		var result struct{ First map[string]time.Time }
		if err != nil || json.Unmarshal(data, &result) != nil || len(result.First) != len(nodes) {
			t.Errorf("attempt %d did not converge: %s %v", attempt, data, err)
		}
	}
	for _, node := range nodes {
		for attempt := 1; attempt <= 2; attempt++ {
			log := fmt.Sprintf("/root/measure/client/client-%s-%d-%s.jsonl", obj.GetUID(), attempt, node)
			data, err := exec.CommandContext(t.Context(), "docker", "exec", node, "cat", log).Output()
			for _, part := range []string{`"version":"v1"`, `"version":"v2"`, `"final":true`} {
				if err != nil || !strings.Contains(string(data), part) {
					t.Errorf("%s missing %s: %v", log, part, err)
				}
			}
		}
	}
}
