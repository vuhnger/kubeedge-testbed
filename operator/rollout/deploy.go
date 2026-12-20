package rollout

import (
	"context"
	"errors"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	apps "k8s.io/api/apps/v1"
	v1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/wait"
	"k8s.io/utils/ptr"
	"net"
	"path/filepath"
	"sigs.k8s.io/yaml"
	"slices"
	"time"
)

func (l *Lab) configure(obj meta.Object, template *v1.PodTemplateSpec) {
	obj.SetLabels(map[string]string{owner: l.UID})
	template.Labels[owner] = l.UID
	template.Spec.AutomountServiceAccountToken = ptr.To(false)
	template.Spec.Containers[0].Image = l.Images[registry.Old].Reference
}

func (l *Lab) deploy(ctx context.Context, a engine.Attempt) error {
	var service v1.Service
	if err := yaml.Unmarshal([]byte(l.Manifests[l.Spec.Shared.ConfigMap].YAML), &service); err != nil {
		return err
	}
	service.Labels = map[string]string{owner: l.UID}
	service.Spec.Selector[owner] = l.UID
	svc, err := l.API.CoreV1().Services(namespace).Create(ctx, &service, meta.CreateOptions{})
	if err != nil {
		return err
	}
	l.address = svc.Spec.ClusterIP
	l.url = "http://" + net.JoinHostPort(svc.Spec.ClusterIP, "80") + "/"
	variant, err := l.variant(a)
	if err != nil {
		return err
	}
	if err := l.createWorkload(ctx, variant.Workload.ConfigMap); err != nil {
		return err
	}
	return wait.PollUntilContextCancel(ctx, time.Second, true, l.available)
}

func (l *Lab) createWorkload(ctx context.Context, name string) error {
	data := []byte(l.Manifests[name].YAML)
	api := l.API.AppsV1()
	switch name {
	case "web-deployment":
		var d apps.Deployment
		if err := yaml.Unmarshal(data, &d); err != nil {
			return err
		}
		l.configure(&d, &d.Spec.Template)
		created, err := api.Deployments(namespace).Create(ctx, &d, meta.CreateOptions{})
		if err != nil {
			return err
		}
		l.resource, l.workload = "deployments", created.UID
	case "web-daemonset":
		var d apps.DaemonSet
		if err := yaml.Unmarshal(data, &d); err != nil {
			return err
		}
		l.configure(&d, &d.Spec.Template)
		created, err := api.DaemonSets(namespace).Create(ctx, &d, meta.CreateOptions{})
		if err != nil {
			return err
		}
		l.resource, l.workload = "daemonsets", created.UID
	default:
		return fmt.Errorf("unknown workload %s", name)
	}
	return nil
}

func (l *Lab) available(ctx context.Context) (bool, error) {
	api := l.API.AppsV1()
	var count int32
	if l.resource == "deployments" {
		d, err := api.Deployments(namespace).Get(ctx, "web", meta.GetOptions{})
		if err != nil {
			return false, err
		}
		if d.UID != l.workload {
			return false, errors.New("deployment replaced")
		}
		count = d.Status.AvailableReplicas
	} else {
		d, err := api.DaemonSets(namespace).Get(ctx, "web", meta.GetOptions{})
		if err != nil {
			return false, err
		}
		if d.UID != l.workload {
			return false, errors.New("daemonset replaced")
		}
		count = d.Status.NumberAvailable
	}
	if int(count) != len(l.Nodes) {
		return false, nil
	}
	pods, err := l.pods(ctx, "app=web")
	return l.onePerNode(pods, func(p *v1.Pod) bool {
		return ready(p) && p.Spec.Containers[0].Image == l.Images[registry.Old].Reference
	}), err
}

func (l *Lab) onePerNode(pods []v1.Pod, valid func(*v1.Pod) bool) bool {
	if len(pods) != len(l.Nodes) {
		return false
	}
	seen := map[string]bool{}
	for i := range pods {
		node := pods[i].Spec.NodeName
		if seen[node] || !slices.Contains(l.Nodes, node) || !valid(&pods[i]) {
			return false
		}
		seen[node] = true
	}
	return true
}

func (l *Lab) reach(ctx context.Context, a engine.Attempt) error {
	if l.Reach == nil {
		return nil
	}
	var last error
	err := wait.PollUntilContextCancel(ctx, 5*time.Second, true, func(ctx context.Context) (bool, error) {
		err := l.Reach(ctx, a, l.address)
		if ctx.Err() == nil {
			last = err
		}
		return err == nil, nil
	})
	if err != nil {
		return fmt.Errorf("routers did not reach the service: %w", errors.Join(last, err))
	}
	return nil
}

func (l *Lab) startClients(ctx context.Context, a engine.Attempt, c *engine.StartClients) error {
	if err := l.reach(ctx, a); err != nil {
		return err
	}
	for _, node := range l.Nodes {
		pod := l.clientPod(node, a, c)
		if _, err := l.API.CoreV1().Pods(namespace).Create(ctx, pod, meta.CreateOptions{}); err != nil {
			return err
		}
	}
	if err := wait.PollUntilContextCancel(ctx, time.Second, true, l.running); err != nil {
		return err
	}
	return engine.SaveJSON(filepath.Join(l.dir(a), "steady.json"), time.Now().UTC())
}

func (l *Lab) running(ctx context.Context) (bool, error) {
	pods, err := l.pods(ctx, "app="+clientLabel)
	return l.onePerNode(pods, func(p *v1.Pod) bool { return p.DeletionTimestamp == nil && p.Status.Phase == v1.PodRunning }), err
}

func (l *Lab) clientPod(node string, a engine.Attempt, c *engine.StartClients) *v1.Pod {
	limits := v1.ResourceList{v1.ResourceCPU: resource.MustParse("500m"), v1.ResourceMemory: resource.MustParse("32Mi"), v1.ResourceEphemeralStorage: resource.MustParse("16Mi")}
	path := fmt.Sprintf("/logs/client-%s-%d-%s.jsonl", l.UID, a.Number, node)
	return &v1.Pod{
		ObjectMeta: meta.ObjectMeta{GenerateName: "client-", Labels: map[string]string{"app": clientLabel, owner: l.UID}},
		Spec: v1.PodSpec{
			NodeName: node, RestartPolicy: v1.RestartPolicyNever, AutomountServiceAccountToken: ptr.To(false),
			SecurityContext: &v1.PodSecurityContext{RunAsUser: ptr.To(int64(65534)), RunAsGroup: ptr.To(int64(65534)), RunAsNonRoot: ptr.To(true), SeccompProfile: &v1.SeccompProfile{Type: v1.SeccompProfileTypeRuntimeDefault}},
			Containers: []v1.Container{{
				Name: "client", Image: l.Images[c.Image].Reference, ImagePullPolicy: v1.PullIfNotPresent,
				Args:            []string{"-url", l.url, "-client", node, "-log", path, "-interval", c.Interval, "-deadline", c.Deadline},
				SecurityContext: &v1.SecurityContext{ReadOnlyRootFilesystem: ptr.To(true), AllowPrivilegeEscalation: ptr.To(false), Capabilities: &v1.Capabilities{Drop: []v1.Capability{"ALL"}}},
				Resources:       v1.ResourceRequirements{Requests: limits, Limits: limits},
				VolumeMounts:    []v1.VolumeMount{{Name: "logs", MountPath: "/logs"}},
			}},
			Volumes: []v1.Volume{{Name: "logs", VolumeSource: v1.VolumeSource{HostPath: &v1.HostPathVolumeSource{Path: "/root/measure/client", Type: ptr.To(v1.HostPathDirectory)}}}},
		}}
}
