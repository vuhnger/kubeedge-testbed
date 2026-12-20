package rollout

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	v1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/apimachinery/pkg/util/wait"
)

const (
	restartMark   = "testbed.vuhnger.github.io/run"
	meshNamespace = "kubeedge"
	meshName      = "edgemesh-agent"
)

type meshState struct{ Original string }

func (l *Lab) variant(a engine.Attempt) (engine.Variant, error) {
	for _, v := range l.Spec.Variants {
		if v.Name == a.Variant {
			return v, nil
		}
	}
	return engine.Variant{}, fmt.Errorf("unknown variant %s", a.Variant)
}

func (l *Lab) switchMesh(ctx context.Context, a engine.Attempt) error {
	v, err := l.variant(a)
	if err != nil || v.EdgeMesh == "" {
		return err
	}
	if err := l.saveMeshImage(ctx); err != nil {
		return err
	}
	var restart func(context.Context) error
	if l.Spec.RestartEdgeCore {
		restart = func(ctx context.Context) error { return l.Restart(ctx, a) }
	}
	return l.setMesh(ctx, l.Mesh[v.EdgeMesh], fmt.Sprintf("%s-%d", l.UID, a.Number), restart)
}

func (l *Lab) saveMeshImage(ctx context.Context) error {
	if _, err := os.Stat(l.meshFile()); !errors.Is(err, os.ErrNotExist) {
		return err
	}
	ds, err := l.API.AppsV1().DaemonSets(meshNamespace).Get(ctx, meshName, meta.GetOptions{})
	if err != nil {
		return err
	}
	current, err := meshContainer(ds.Spec.Template.Spec)
	if err != nil {
		return err
	}
	return engine.SaveJSON(l.meshFile(), meshState{Original: current.Image})
}

func (l *Lab) restoreMesh(ctx context.Context) error {
	data, err := os.ReadFile(l.meshFile())
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var state meshState
	if err := json.Unmarshal(data, &state); err != nil {
		return err
	}
	return l.setMesh(ctx, state.Original, l.UID+"-restore", nil)
}

func (l *Lab) meshFile() string { return filepath.Join(l.Folder, "edgemesh.json") }

func meshContainer(spec v1.PodSpec) (v1.Container, error) {
	for _, c := range spec.Containers {
		if c.Name == meshName {
			return c, nil
		}
	}
	return v1.Container{}, errors.New("no edgemesh-agent container")
}

func (l *Lab) setMesh(ctx context.Context, image, mark string, restart func(context.Context) error) error {
	sets := l.API.AppsV1().DaemonSets(meshNamespace)
	ds, err := sets.Get(ctx, meshName, meta.GetOptions{})
	if err != nil {
		return err
	}
	current, err := meshContainer(ds.Spec.Template.Spec)
	if err != nil {
		return err
	}
	if ds.Spec.Template.Annotations[restartMark] != mark || current.Image != image {
		if restart != nil {
			if err := restart(ctx); err != nil {
				return err
			}
		}
		patch, err := json.Marshal(map[string]any{"spec": map[string]any{"template": map[string]any{
			"metadata": map[string]any{"annotations": map[string]string{restartMark: mark}},
			"spec":     map[string]any{"containers": []map[string]string{{"name": meshName, "image": image}}},
		}}})
		if err != nil {
			return err
		}
		if _, err := sets.Patch(ctx, meshName, types.StrategicMergePatchType, patch, meta.PatchOptions{}); err != nil {
			return err
		}
	}
	return wait.PollUntilContextCancel(ctx, time.Second, true, func(ctx context.Context) (bool, error) {
		return l.meshReady(ctx, image, mark)
	})
}

func (l *Lab) meshReady(ctx context.Context, image, mark string) (bool, error) {
	ds, err := l.API.AppsV1().DaemonSets(meshNamespace).Get(ctx, meshName, meta.GetOptions{})
	if err != nil {
		return false, err
	}
	pods, err := l.API.CoreV1().Pods(meshNamespace).List(ctx, meta.ListOptions{LabelSelector: labels.SelectorFromSet(ds.Spec.Selector.MatchLabels).String()})
	if err != nil {
		return false, err
	}
	desired := int(ds.Status.DesiredNumberScheduled)
	if desired == 0 || len(pods.Items) != desired {
		return false, nil
	}
	for i := range pods.Items {
		p := &pods.Items[i]
		c, err := meshContainer(p.Spec)
		if err != nil || p.Annotations[restartMark] != mark || c.Image != image || !ready(p) {
			return false, nil
		}
	}
	return true, nil
}
