package main

import (
	"context"
	"io"
	"os"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	apps "k8s.io/api/apps/v1"
	core "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/util/wait"
	"k8s.io/apimachinery/pkg/util/yaml"
	"k8s.io/client-go/rest"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/envtest"
)

func cluster(t *testing.T) (client.Client, *rest.Config) {
	t.Helper()
	if os.Getenv("KUBEBUILDER_ASSETS") == "" {
		t.Skip("set KUBEBUILDER_ASSETS to run the Kubernetes integration tests")
	}
	env := &envtest.Environment{CRDDirectoryPaths: []string{"crd"}, ErrorIfCRDPathMissing: true}
	config, err := env.Start()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := env.Stop(); err != nil {
			t.Error(err)
		}
	})
	api, err := client.New(config, client.Options{})
	if err != nil {
		t.Fatal(err)
	}
	return api, config
}

func idle(name string) *unstructured.Unstructured {
	obj := &unstructured.Unstructured{}
	obj.SetGroupVersionKind(schema.GroupVersionKind{Group: "testbed.vuhnger.github.io", Version: "v1alpha1", Kind: "Campaign"})
	obj.SetName(name)
	obj.SetNamespace("default")
	obj.Object["spec"] = map[string]any{"run": []any{map[string]any{"wait": "1s"}}, "record": []any{"resources"}}
	return obj
}

func TestCampaignAdmission(t *testing.T) {
	api, _ := cluster(t)
	for name, fields := range map[string]map[string]any{
		"two-steps":                      {"run": []any{map[string]any{"deploy": map[string]any{}, "wait": "1s"}}},
		"empty-step":                     {"run": []any{map[string]any{}}},
		"unknown-condition":              {"run": []any{map[string]any{"waitUntil": map[string]any{"condition": "ready", "limit": "1s", "then": "1s"}}}},
		"unknown-step":                   {"run": []any{map[string]any{"exec": "echo"}}},
		"unknown-field":                  {"typo": true},
		"calibration-outside-pilot":      {"calibrationOnly": true},
		"rollout-pilot-calibration-idle": {"calibrationOnly": true},
		"unknown-recorder":               {"record": []any{"other"}},
		"negative-wait":                  {"run": []any{map[string]any{"wait": "-1s"}}},
		"zero-wait":                      {"run": []any{map[string]any{"wait": "0s"}}},
		"negative-cut":                   {"variants": []any{map[string]any{"name": "cut", "cut": "-1s"}}},
		"empty":                          {"run": []any{}},
		"negative":                       {"repetitions": int64(-1)},
	} {
		obj := idle(name)
		for key, value := range fields {
			obj.Object["spec"].(map[string]any)[key] = value
		}
		if err := api.Create(t.Context(), obj, client.FieldValidation("Strict")); err == nil {
			t.Errorf("accepted %s", name)
		}
	}
	rollout := rolloutCampaign(t)
	if err := api.Create(t.Context(), rollout, client.FieldValidation("Strict")); err != nil {
		t.Fatal(err)
	}
	for _, field := range []string{"shared", "workload", "run", "deployment", "daemonset"} {
		incomplete := rolloutCampaign(t)
		incomplete.SetName("rollout-pilot-calibration-invalid-" + field)
		fields := incomplete.Object["spec"].(map[string]any)
		fields["calibrationOnly"] = true
		switch field {
		case "deployment", "daemonset":
			for _, item := range fields["variants"].([]any) {
				item.(map[string]any)["workload"] = map[string]any{"configMap": "web-" + field}
			}
		case "workload":
			delete(fields["variants"].([]any)[0].(map[string]any), "workload")
		case "run":
			fields["run"] = []any{map[string]any{"wait": "1s"}}
		default:
			delete(fields, field)
		}
		if err := api.Create(t.Context(), incomplete, client.FieldValidation("Strict")); err == nil {
			t.Errorf("accepted invalid calibration input %s", field)
		}
	}
	control := rolloutCampaign(t)
	control.SetName("rollout-control")
	control.Object["spec"].(map[string]any)["variants"].([]any)[0].(map[string]any)["cut"] = "0s"
	if err := api.Create(t.Context(), control, client.FieldValidation("Strict")); err != nil {
		t.Fatal(err)
	}
	pilot := rolloutCampaign(t)
	pilot.SetName("rollout-pilot-calibration")
	pilot.Object["spec"].(map[string]any)["calibrationOnly"] = true
	if err := api.Create(t.Context(), pilot, client.FieldValidation("Strict")); err != nil {
		t.Fatal(err)
	}
	spec, err := parseSpec(pilot)
	if err != nil || !spec.CalibrationOnly {
		t.Fatalf("lost calibration flag: %v", err)
	}
	valid := idle("valid")
	if err := api.Create(t.Context(), valid, client.FieldValidation("Strict")); err != nil {
		t.Fatal(err)
	}
	valid.Object["spec"].(map[string]any)["repetitions"] = int64(2)
	if err := api.Update(t.Context(), valid); err == nil {
		t.Fatal("changed accepted campaign")
	}
}

type standInLab struct{}

func (standInLab) Reset(context.Context, engine.Attempt) error   { return nil }
func (standInLab) Start(context.Context, engine.Attempt) error   { return nil }
func (standInLab) Collect(context.Context, engine.Attempt) error { return nil }
func (standInLab) Close(context.Context) error                   { return nil }

func waitForPhase(t *testing.T, api client.Client, name, want string) *unstructured.Unstructured {
	t.Helper()
	obj := idle(name)
	var phase string
	err := wait.PollUntilContextTimeout(t.Context(), 20*time.Millisecond, 15*time.Second, true, func(ctx context.Context) (bool, error) {
		if err := api.Get(ctx, client.ObjectKeyFromObject(obj), obj); err != nil {
			return false, err
		}
		phase, _, _ = unstructured.NestedString(obj.Object, "status", "phase")
		return phase == want, nil
	})
	if err != nil {
		t.Fatalf("%s phase %q, want %q: %v", name, phase, want, err)
	}
	return obj
}

func TestServe(t *testing.T) {
	api, config := cluster(t)
	ctx, cancel := context.WithCancel(t.Context())
	finished := make(chan error, 1)
	folder := t.TempDir()
	go func() {
		finished <- serve(ctx, config, folder, func(string, string, engine.Spec) engine.Lab { return standInLab{} })
	}()
	t.Cleanup(func() {
		cancel()
		if err := <-finished; err != nil {
			t.Error(err)
		}
	})
	first := idle("first")
	first.Object["spec"].(map[string]any)["run"] = []any{map[string]any{"wait": "2s"}}
	if err := api.Create(ctx, first); err != nil {
		t.Fatal(err)
	}
	waitForPhase(t, api, "first", "Measuring")
	second := idle("second")
	if err := api.Create(ctx, second); err != nil {
		t.Fatal(err)
	}
	queued := waitForPhase(t, api, "second", "Queued")
	start, _, _ := unstructured.NestedString(queued.Object, "status", "start")
	waitForPhase(t, api, "first", "Done")
	done := waitForPhase(t, api, "second", "Done")
	valid, _, _ := unstructured.NestedInt64(done.Object, "status", "valid")
	seed, _, _ := unstructured.NestedInt64(done.Object, "status", "seed")
	accepted, err := time.Parse(time.RFC3339Nano, start)
	if err != nil || valid != 1 || seed != accepted.Unix() {
		t.Fatalf("%v, queued at %q", done.Object, start)
	}
}

func TestCheckNodes(t *testing.T) {
	var nodes []core.Node
	for _, name := range []string{"cloud", "edge-1", "edge-2", "edge-3"} {
		node := core.Node{}
		node.Name = name
		node.Status.Conditions = []core.NodeCondition{{Type: core.NodeReady, Status: core.ConditionTrue}}
		nodes = append(nodes, node)
	}
	if err := checkNodes(nodes); err != nil {
		t.Fatal(err)
	}
	if checkNodes(nodes[:3]) == nil {
		t.Fatal("ignored a missing router")
	}
	nodes[0].Status.Conditions[0].Status = core.ConditionUnknown
	if checkNodes(nodes) == nil {
		t.Fatal("ignored unknown readiness")
	}

}

func TestAccessPolicy(t *testing.T) {
	api, config := cluster(t)
	ctx := t.Context()
	file, err := os.Open("../manifests/operator/access.yaml")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	if err := api.Create(ctx, &core.Namespace{ObjectMeta: meta.ObjectMeta{Name: "kubeedge"}}); err != nil && !apierrors.IsAlreadyExists(err) {
		t.Fatal(err)
	}
	decoder := yaml.NewYAMLOrJSONDecoder(file, 4096)
	for {
		obj := &unstructured.Unstructured{}
		err := decoder.Decode(obj)
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		if err := api.Create(ctx, obj); err != nil {
			t.Fatal(err)
		}
	}
	if err := api.Create(ctx, idle("test")); err != nil {
		t.Fatal(err)
	}
	viewer := rest.CopyConfig(config)
	viewer.Impersonate.UserName = "system:serviceaccount:testbed:viewer"
	reader, err := client.New(viewer, client.Options{})
	if err != nil {
		t.Fatal(err)
	}
	obj := idle("test")
	if err := wait.PollUntilContextTimeout(ctx, 100*time.Millisecond, 5*time.Second, true, func(ctx context.Context) (bool, error) {
		err := reader.Get(ctx, client.ObjectKeyFromObject(obj), obj)
		if apierrors.IsForbidden(err) {
			return false, nil
		}
		return err == nil, err
	}); err != nil {
		t.Fatal(err)
	}
	for _, err := range []error{
		reader.Create(ctx, idle("other")),
		reader.Status().Update(ctx, obj),
		reader.Get(ctx, client.ObjectKey{Namespace: "testbed", Name: "router-ssh"}, &core.Secret{}),
		reader.Delete(ctx, obj),
		reader.List(ctx, &core.PodList{}, client.InNamespace("default")),
	} {
		if !apierrors.IsForbidden(err) {
			t.Fatalf("expected forbidden, got %v", err)
		}
	}
	operatorConfig := rest.CopyConfig(config)
	operatorConfig.Impersonate.UserName = "system:serviceaccount:testbed:operator"
	executor, err := client.New(operatorConfig, client.Options{})
	if err != nil {
		t.Fatal(err)
	}
	key := client.ObjectKey{Namespace: "default", Name: "unrelated"}
	for _, err := range []error{
		executor.Get(ctx, key, &core.Secret{}),
		executor.Get(ctx, key, &core.ConfigMap{}),
		executor.Get(ctx, key, &apps.Deployment{}),
		executor.Get(ctx, client.ObjectKey{Namespace: "testbed", Name: "web"}, &core.Service{}),
		executor.Get(ctx, client.ObjectKey{Namespace: "kubeedge", Name: "cloud-iptables-manager"}, &apps.DaemonSet{}),
		executor.Get(ctx, client.ObjectKey{Namespace: "kubeedge", Name: "cloudcore"}, &apps.Deployment{}),
		executor.Get(ctx, client.ObjectKey{Namespace: "kubeedge", Name: "edgemesh-agent-cfg"}, &core.ConfigMap{}),
		executor.List(ctx, &apps.DaemonSetList{}, client.InNamespace("kubeedge")),
		executor.Delete(ctx, &apps.DaemonSet{ObjectMeta: meta.ObjectMeta{Namespace: "kubeedge", Name: "edgemesh-agent"}}),
	} {
		if !apierrors.IsForbidden(err) {
			t.Fatalf("operator expected forbidden, got %v", err)
		}
	}
	if err := executor.Get(ctx, client.ObjectKey{Namespace: "kubeedge", Name: "edgemesh-agent"}, &apps.DaemonSet{}); !apierrors.IsNotFound(err) {
		t.Fatalf("operator reading the EdgeMesh DaemonSet got %v, want not found", err)
	}
}

func TestHeadlampDeployment(t *testing.T) {
	file, err := os.Open("../manifests/operator/headlamp.yaml")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	var deployment apps.Deployment
	if err := yaml.NewYAMLOrJSONDecoder(file, 4096).Decode(&deployment); err != nil {
		t.Fatal(err)
	}
	pod := deployment.Spec.Template.Spec
	if pod.ServiceAccountName != "viewer" {
		t.Fatalf("unexpected Headlamp identity: %q", pod.ServiceAccountName)
	}
	resources := pod.Containers[0].Resources
	for _, name := range []core.ResourceName{core.ResourceMemory, core.ResourceCPU, core.ResourceEphemeralStorage} {
		amount := resources.Requests[name]
		if amount.Sign() <= 0 {
			t.Errorf("missing resource request for %s", name)
		}
	}
	if resources.Limits.Memory().Cmp(*resources.Requests.Memory()) < 0 {
		t.Fatal("memory limit below request")
	}
}

func TestOperator_Next(t *testing.T) {
	obj := idle("bad")
	obj.Object["spec"].(map[string]any)["rest"] = "99999999999999999999h"
	obj.Object["status"] = map[string]any{"phase": "Queued", "start": time.Now().UTC().Format(time.RFC3339Nano)}
	valid := idle("valid")
	valid.Object["status"] = map[string]any{"phase": "Queued", "start": time.Now().UTC().Format(time.RFC3339Nano)}
	api := fake.NewClientBuilder().WithStatusSubresource(obj).WithObjects(obj, valid).Build()
	worker := operator{api: api, root: t.TempDir()}
	next, err := worker.next(t.Context())
	if err != nil || next == nil || next.GetName() != valid.GetName() {
		t.Fatalf("valid campaign did not start %v, %v", next, err)
	}
	if err := api.Get(t.Context(), client.ObjectKeyFromObject(obj), obj); err != nil {
		t.Fatal(err)
	}
	if phase(obj) != "Blocked" || len(obj.GetFinalizers()) != 0 {
		t.Fatal(obj)
	}
}

func TestOperator_Work(t *testing.T) {
	obj := idle("missed")
	api := fake.NewClientBuilder().WithStatusSubresource(obj).WithObjects(obj).Build()
	worker := operator{api: api, root: t.TempDir(), wake: make(chan struct{}, 1), newLab: func(string, string, engine.Spec) engine.Lab { return standInLab{} }}
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- worker.work(ctx) }()
	err := wait.PollUntilContextCancel(ctx, 50*time.Millisecond, true, func(ctx context.Context) (bool, error) {
		if err := api.Get(ctx, client.ObjectKeyFromObject(obj), obj); err != nil {
			return false, err
		}
		return phase(obj) == "Done", nil
	})
	cancel()
	if workErr := <-done; err != nil || workErr != nil {
		t.Fatal(phase(obj), err, workErr)
	}
}
