package rollout

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/kubernetes"
	"os"
	"path/filepath"
	"slices"
	"time"
)

type Lab struct {
	engine.Lab
	API                      kubernetes.Interface
	Nodes                    []string
	Spec                     engine.Spec
	Folder, UID, ManifestDir string
	Resolve                  func(context.Context, string) (registry.Image, error)
	Prepare                  func(context.Context, engine.Attempt, map[string]registry.Image) error
	Cut                      func(context.Context, engine.Attempt, time.Duration, time.Duration) error
	Pin                      func(context.Context, string) (string, error)
	Reach                    func(context.Context, engine.Attempt, string) error
	Restart                  func(context.Context, engine.Attempt) error
	*inputs
	recorder      *apiRecorder
	resource, url string
	address       string
	workload      types.UID
	applied       time.Time
}

func (l *Lab) rollout() bool {
	return slices.ContainsFunc(l.Spec.Run, func(step engine.StepSpec) bool { return step.Deploy != nil })
}

func (l *Lab) dir(a engine.Attempt) string {
	return filepath.Join(l.Folder, fmt.Sprintf("%s-%d", l.UID, a.Number))
}

func (l *Lab) Start(ctx context.Context, a engine.Attempt) error {
	if err := os.MkdirAll(l.dir(a), 0700); err != nil {
		return err
	}
	if err := l.Lab.Start(ctx, a); err != nil {
		return err
	}
	if slices.Contains(l.Spec.Record, "api") {
		r, err := startAPI(ctx, l.API, l.dir(a))
		if err != nil {
			return err
		}
		l.recorder = r
	}
	return nil
}

func (l *Lab) RunStep(ctx context.Context, a engine.Attempt, s engine.StepSpec) (string, error) {
	switch {
	case s.Deploy != nil:
		return "", l.deploy(ctx, a)
	case s.StartClients != nil:
		return "", l.startClients(ctx, a, s.StartClients)
	case s.PatchImage != nil:
		return "", l.patch(ctx, a, s.PatchImage)
	case s.Cut != nil:
		return "", l.cut(ctx, a)
	case s.WaitUntil != nil:
		then, _ := time.ParseDuration(s.WaitUntil.Then)
		limit, _ := time.ParseDuration(s.WaitUntil.Limit)
		return l.recorder.wait(ctx, l.applied, then, limit)
	default:
		return "", errors.New("unknown rollout step")
	}
}

func (l *Lab) patch(ctx context.Context, a engine.Attempt, s *engine.PatchImage) error {
	if ok, err := l.available(ctx); err != nil || !ok {
		return errors.Join(errors.New("lost v1 readiness before patch"), err)
	}
	if slices.Contains(l.Spec.Record, "clients") {
		if ok, err := l.running(ctx); err != nil || !ok {
			return errors.Join(errors.New("client lost before patch"), err)
		}
	}
	next := l.Images[s.Image].Reference
	if err := l.recorder.begin(l.Nodes, l.Images[registry.Old].Reference, next, l.UID); err != nil {
		return err
	}
	var err error
	l.applied, err = sendPatch(ctx, l.API, l.dir(a), l.resource, l.workload, next)
	return err
}

func (l *Lab) cut(ctx context.Context, a engine.Attempt) error {
	v, err := l.variant(a)
	if err != nil {
		return err
	}
	length, err := time.ParseDuration(v.Cut)
	if err != nil || length < 0 {
		return fmt.Errorf("variant %s has no cut length", v.Name)
	}
	if length == 0 {
		return nil
	}
	var lag time.Duration
	if v.Lag != "" {
		if lag, err = time.ParseDuration(v.Lag); err != nil {
			return fmt.Errorf("variant %s has an invalid lag: %w", v.Name, err)
		}
	}
	return l.Cut(ctx, a, length, lag)
}

func (l *Lab) Close(ctx context.Context) error {
	return errors.Join(l.Lab.Close(ctx), l.restoreMesh(ctx))
}

func sendPatch(ctx context.Context, api kubernetes.Interface, dir, resource string, uid types.UID, image string) (time.Time, error) {
	intent := filepath.Join(dir, "intent.json")
	if _, err := os.Stat(intent); !errors.Is(err, os.ErrNotExist) {
		return time.Time{}, errors.New("patch already attempted")
	}
	patch, err := json.Marshal(map[string]any{"metadata": map[string]any{"uid": uid}, "spec": map[string]any{"template": map[string]any{"spec": map[string]any{"containers": []map[string]string{{"name": "web", "image": image}}}}}})
	if err != nil {
		return time.Time{}, err
	}
	if err := engine.WriteFile(intent, patch); err != nil {
		return time.Time{}, err
	}
	request := api.AppsV1().RESTClient().Patch(types.StrategicMergePatchType).MaxRetries(0).Namespace(namespace).Resource(resource).Name("web").Body(patch)
	sent := time.Now()
	err = request.Do(ctx).Error()
	response := time.Now()
	result := map[string]any{"apply_sent": sent.UTC(), "response": response.UTC()}
	if err == nil {
		result["t_apply"] = response.UTC()
	} else {
		result["ambiguous"] = true
		result["error"] = err.Error()
		err = fmt.Errorf("ambiguous patch response: %w", err)
	}
	return response, errors.Join(err, engine.SaveJSON(filepath.Join(dir, "apply.json"), result))
}

func (l *Lab) Stop() error {
	if l.recorder == nil {
		return nil
	}
	r := l.recorder
	l.recorder = nil
	return r.close()
}

func (l *Lab) Collect(ctx context.Context, a engine.Attempt) error {
	var apiErr, clientErr error
	if slices.Contains(l.Spec.Record, "api") {
		path := filepath.Join(l.dir(a), "api.verified")
		if l.recorder != nil {
			if apiErr = l.Stop(); apiErr == nil {
				apiErr = engine.WriteFile(path, nil)
			}
		} else {
			_, apiErr = os.Stat(path)
		}
	}
	if slices.Contains(l.Spec.Record, "clients") {
		clientErr = l.stopClients(ctx)
	}
	return errors.Join(apiErr, clientErr, l.Lab.Collect(ctx, a))
}
