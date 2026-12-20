package main

import (
	"context"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	"github.com/vuhnger/kubeedge-testbed/operator/rollout"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"
	"log"
	"maps"
	"net/http"
	"slices"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
	core "k8s.io/api/core/v1"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

var addresses = map[string]string{"edge-1": "10.10.0.11", "edge-2": "10.10.0.12", "edge-3": "10.10.0.13"}

type testbed struct {
	engine.Lab
	api client.Reader
}

func checkNodes(nodes []core.Node) error {
	ready := map[string]bool{}
	for _, node := range nodes {
		for _, condition := range node.Status.Conditions {
			if condition.Type == core.NodeReady {
				ready[node.Name] = condition.Status == core.ConditionTrue
			}
		}
	}
	if !ready["cloud"] {
		return fmt.Errorf("cloud is not Ready")
	}
	for name := range addresses {
		if !ready[name] {
			return fmt.Errorf("%s is not Ready", name)
		}
	}
	return nil
}

func (t testbed) Reset(ctx context.Context, attempt engine.Attempt) error {
	var nodes core.NodeList
	if err := t.api.List(ctx, &nodes); err != nil {
		return err
	}
	if err := checkNodes(nodes.Items); err != nil {
		return err
	}
	return t.Lab.Reset(ctx, attempt)
}

func main() {
	ctrl.SetLogger(zap.New())
	config := ctrl.GetConfigOrDie()
	api, err := client.New(config, client.Options{})
	if err != nil {
		log.Fatal(err)
	}
	sshConfig, err := routers.SSHConfig("/etc/testbed/ssh")
	if err != nil {
		log.Fatal(err)
	}
	nodes := map[string]routers.Router{}
	for name, address := range addresses {
		nodes[name] = routers.SSH{Address: address, Config: sshConfig}
	}
	transport, err := rest.HTTPClientFor(config)
	if err != nil {
		log.Fatal(err)
	}
	transport.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	kube, err := kubernetes.NewForConfigAndClient(config, transport)
	if err != nil {
		log.Fatal(err)
	}
	err = serve(ctrl.SetupSignalHandler(), config, "/var/lib/testbed/campaigns", func(folder, uid string, spec engine.Spec) engine.Lab {
		lab := routers.NewLab(folder, uid, spec.Record, nodes)
		lab.CalibrationOnly = spec.CalibrationOnly
		if spec.Shared.ConfigMap != "" {
			lab.ReadClock = routers.CloudClock
			lab.ReadCloudTrackingLog = routers.CloudTrackingLog
		}
		return &rollout.Lab{Lab: testbed{Lab: lab, api: api}, API: kube, Nodes: slices.Sorted(maps.Keys(nodes)), Spec: spec, Folder: folder, UID: uid, ManifestDir: "/manifests", Resolve: registry.Resolve, Prepare: lab.Prepare, Cut: lab.Cut, Pin: registry.Pin, Reach: lab.Reach, Restart: lab.Restart}
	})
	if err != nil {
		log.Fatal(err)
	}
}
