package rollout

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	apps "k8s.io/api/apps/v1"
	v1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
)

const (
	stockMesh    = "registry.cloud:5000/edgemesh-agent:v1.17.0"
	patchedMesh  = "registry.cloud:5000/edgemesh-agent:v1.17.0-dial"
	stockDigest  = "registry.cloud:5000/edgemesh-agent@sha256:aaaa"
	patchDigest  = "registry.cloud:5000/edgemesh-agent@sha256:bbbb"
	agentsPerSet = 4
)

func meshSet() *apps.DaemonSet {
	labels := map[string]string{"k8s-app": "kubeedge", "kubeedge": "edgemesh-agent"}
	return &apps.DaemonSet{
		ObjectMeta: meta.ObjectMeta{Name: "edgemesh-agent", Namespace: "kubeedge"},
		Spec: apps.DaemonSetSpec{
			Selector: &meta.LabelSelector{MatchLabels: labels},
			Template: v1.PodTemplateSpec{
				ObjectMeta: meta.ObjectMeta{Labels: labels},
				Spec:       v1.PodSpec{Containers: []v1.Container{{Name: "edgemesh-agent", Image: stockMesh}}},
			},
		},
		Status: apps.DaemonSetStatus{DesiredNumberScheduled: agentsPerSet},
	}
}

func runAgents(ctx context.Context, api kubernetes.Interface) {
	var served string
	for ctx.Err() == nil {
		ds, err := api.AppsV1().DaemonSets("kubeedge").Get(ctx, "edgemesh-agent", meta.GetOptions{})
		if err == nil {
			template := ds.Spec.Template
			state := template.Annotations[restartMark] + " " + template.Spec.Containers[0].Image
			if state != served {
				pods := api.CoreV1().Pods("kubeedge")
				list, _ := pods.List(ctx, meta.ListOptions{})
				for _, p := range list.Items {
					_ = pods.Delete(ctx, p.Name, meta.DeleteOptions{})
				}
				for i := range agentsPerSet {
					_, _ = pods.Create(ctx, &v1.Pod{
						ObjectMeta: meta.ObjectMeta{Name: "agent-" + string(rune('a'+i)), Namespace: "kubeedge", Labels: template.Labels, Annotations: template.Annotations},
						Spec:       template.Spec,
						Status:     v1.PodStatus{Conditions: []v1.PodCondition{{Type: v1.PodReady, Status: v1.ConditionTrue}}},
					}, meta.CreateOptions{})
				}
				served = state
			}
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func meshLab(t *testing.T) (*Lab, *fake.Clientset) {
	t.Helper()
	api := fake.NewClientset(meshSet())
	lab := &Lab{API: api, UID: "uid", Folder: t.TempDir(), Nodes: []string{"edge-1", "edge-2"},
		Spec: engine.Spec{Variants: []engine.Variant{{Name: "stock", EdgeMesh: stockMesh}, {Name: "dial", EdgeMesh: patchedMesh}}},
		inputs: &inputs{
			Images: map[string]registry.Image{registry.Client: {Reference: "registry.cloud:5000/client@sha256:cccc"}},
			Mesh:   map[string]string{stockMesh: stockDigest, patchedMesh: patchDigest},
		},
		address: "10.43.245.161",
	}
	var names atomic.Int32
	api.PrependReactor("create", "pods", func(action k8stesting.Action) (bool, runtime.Object, error) {
		if p := action.(k8stesting.CreateAction).GetObject().(*v1.Pod); p.Name == "" {
			p.Name = fmt.Sprint(p.GenerateName, names.Add(1))
		}
		return false, nil, nil
	})
	ctx, stop := context.WithCancel(t.Context())
	t.Cleanup(stop)
	go runAgents(ctx, api)
	return lab, api
}

func meshTemplate(t *testing.T, api kubernetes.Interface) v1.PodTemplateSpec {
	t.Helper()
	ds, err := api.AppsV1().DaemonSets("kubeedge").Get(t.Context(), "edgemesh-agent", meta.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	return ds.Spec.Template
}

func meshWrites(api *fake.Clientset) int {
	writes := 0
	for _, action := range api.Actions() {
		if action.GetResource().Resource == "daemonsets" && action.GetSubresource() == "" && (action.GetVerb() == "patch" || action.GetVerb() == "update") {
			writes++
		}
	}
	return writes
}

func TestEdgeMesh(t *testing.T) {
	t.Run("switch", func(t *testing.T) {
		lab, api := meshLab(t)

		if err := lab.switchMesh(t.Context(), engine.Attempt{Number: 3, Variant: "dial"}); err != nil {
			t.Fatal(err)
		}

		template := meshTemplate(t, api)
		if image := template.Spec.Containers[0].Image; image != patchDigest || template.Annotations[restartMark] != "uid-3" {
			t.Fatalf("image %s, mark %q, want %s and uid-3", image, template.Annotations[restartMark], patchDigest)
		}
		pods, err := api.CoreV1().Pods("kubeedge").List(t.Context(), meta.ListOptions{})
		if err != nil || len(pods.Items) != agentsPerSet {
			t.Fatalf("%d agents, %v", len(pods.Items), err)
		}
		for _, p := range pods.Items {
			if p.Annotations[restartMark] != "uid-3" {
				t.Fatalf("agent %s still runs mark %q", p.Name, p.Annotations[restartMark])
			}
		}
	})

	t.Run("repeat", func(t *testing.T) {
		lab, api := meshLab(t)
		run := engine.Attempt{Number: 3, Variant: "stock"}
		if err := lab.switchMesh(t.Context(), run); err != nil {
			t.Fatal(err)
		}
		before := meshWrites(api)

		if err := lab.switchMesh(t.Context(), run); err != nil {
			t.Fatal(err)
		}

		if after := meshWrites(api); after != before {
			t.Fatalf("%d writes to the DaemonSet on the second reset, want none, as each would bump its generation", after-before)
		}
	})

	t.Run("edgecore", func(t *testing.T) {
		lab, api := meshLab(t)
		lab.Spec.RestartEdgeCore = true
		var restarts []string
		lab.Restart = func(_ context.Context, a engine.Attempt) error {
			restarts = append(restarts, fmt.Sprint(a.Number, " ", meshWrites(api)))
			return nil
		}
		run := engine.Attempt{Number: 3, Variant: "stock"}
		for range 2 {
			if err := lab.switchMesh(t.Context(), run); err != nil {
				t.Fatal(err)
			}
		}
		if err := lab.restoreMesh(t.Context()); err != nil {
			t.Fatal(err)
		}
		if want := []string{"3 0"}; fmt.Sprint(restarts) != fmt.Sprint(want) {
			t.Fatalf("EdgeCore restarts %q, want %q: once, before the agents restart, and not on a retry or at close", restarts, want)
		}
	})

	t.Run("close", func(t *testing.T) {
		lab, api := meshLab(t)
		if err := lab.switchMesh(t.Context(), engine.Attempt{Number: 1, Variant: "dial"}); err != nil {
			t.Fatal(err)
		}
		if err := lab.switchMesh(t.Context(), engine.Attempt{Number: 2, Variant: "stock"}); err != nil {
			t.Fatal(err)
		}

		if err := lab.restoreMesh(t.Context()); err != nil {
			t.Fatal(err)
		}

		if image := meshTemplate(t, api).Spec.Containers[0].Image; image != stockMesh {
			t.Fatalf("image %s after close, want the original %s", image, stockMesh)
		}
	})

	t.Run("reach", func(t *testing.T) {
		lab, api := meshLab(t)
		var calls atomic.Int32
		lab.Reach = func(ctx context.Context, _ engine.Attempt, address string) error {
			if address != "10.43.245.161" {
				t.Errorf("reach asked for %q, want the service address", address)
			}
			clients, err := api.CoreV1().Pods(namespace).List(ctx, meta.ListOptions{})
			if err != nil || len(clients.Items) > 0 {
				t.Errorf("reach checked after %d clients started, %v", len(clients.Items), err)
			}
			if calls.Add(1) < 3 {
				return errors.New("edge-2: EdgeMesh has no rule for default/web")
			}
			return nil
		}
		ctx, cancel := context.WithTimeout(t.Context(), 15*time.Second)
		defer cancel()

		_ = lab.startClients(ctx, engine.Attempt{Number: 1, Variant: "stock"}, &engine.StartClients{Image: registry.Client, Interval: "100ms", Deadline: "2s"})

		clients, err := api.CoreV1().Pods(namespace).List(t.Context(), meta.ListOptions{})
		if calls.Load() != 3 || err != nil || len(clients.Items) != len(lab.Nodes) {
			t.Fatalf("%d reach calls and %d clients, want 3 and %d", calls.Load(), len(clients.Items), len(lab.Nodes))
		}
	})

	t.Run("unreachable", func(t *testing.T) {
		lab, api := meshLab(t)
		var calls atomic.Int32
		lab.Reach = func(ctx context.Context, _ engine.Attempt, _ string) error {
			if calls.Add(1) > 1 {
				<-ctx.Done()
				return errors.New("edge-2: dial tcp 10.10.0.12:22: i/o timeout")
			}
			return errors.New("edge-2: EdgeMesh has no rule for default/web")
		}
		ctx, cancel := context.WithTimeout(t.Context(), 7*time.Second)
		defer cancel()

		err := lab.startClients(ctx, engine.Attempt{Number: 1, Variant: "stock"}, &engine.StartClients{Image: registry.Client, Interval: "100ms", Deadline: "2s"})

		clients, _ := api.CoreV1().Pods(namespace).List(t.Context(), meta.ListOptions{})
		if err == nil || !strings.Contains(err.Error(), "no rule for default/web") || strings.Contains(err.Error(), "i/o timeout") || len(clients.Items) != 0 {
			t.Fatalf("startClients = %v with %d clients, want a reach error and none", err, len(clients.Items))
		}
	})
}
