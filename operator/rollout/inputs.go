package rollout

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
)

type manifest struct {
	YAML   string
	SHA256 string
}

type inputs struct {
	Manifests map[string]manifest
	Images    map[string]registry.Image
	Mesh      map[string]string
}

func (l *Lab) manifest(ctx context.Context, name string) (manifest, error) {
	cm, err := l.API.CoreV1().ConfigMaps(namespace).Get(ctx, name, meta.GetOptions{})
	if err != nil {
		return manifest{}, err
	}
	trusted, err := os.ReadFile(filepath.Join(l.ManifestDir, name+".yaml"))
	if err != nil {
		return manifest{}, err
	}
	raw := cm.Data["manifest.yaml"]
	if raw != string(trusted) {
		return manifest{}, fmt.Errorf("unexpected contents of %s", name)
	}
	return manifest{raw, fmt.Sprintf("%x", sha256.Sum256(trusted))}, nil
}

func checkReferences(s engine.Spec) error {
	if s.Shared.ConfigMap != "web-service" || !slices.Equal(s.Images.Absent, []string{registry.Next}) || !slices.Contains(s.Images.Present, registry.Old) {
		return errors.New("expected web-service, warm web:v1 and cold web:v2")
	}
	for _, tag := range s.Images.Present {
		if tag != registry.Old && tag != registry.Client {
			return fmt.Errorf("unexpected warm image %s", tag)
		}
	}
	for _, v := range s.Variants {
		if name := v.Workload.ConfigMap; name != "web-deployment" && name != "web-daemonset" {
			return fmt.Errorf("unsupported workload %s", name)
		}
		if v.EdgeMesh != "" && !strings.HasPrefix(v.EdgeMesh, registry.EdgeMesh+":") {
			return fmt.Errorf("unexpected EdgeMesh image %s", v.EdgeMesh)
		}
	}
	for _, step := range s.Run {
		if step.StartClients != nil && step.StartClients.Image != registry.Client {
			return errors.New("unexpected client image")
		}
		if step.PatchImage != nil && step.PatchImage.Container != "web" {
			return errors.New("expected web container")
		}
	}
	return nil
}

func (l *Lab) freeze(ctx context.Context) error {
	if l.inputs != nil {
		return nil
	}
	if err := checkReferences(l.Spec); err != nil {
		return err
	}
	path := filepath.Join(l.Folder, "inputs.json")
	var in inputs
	data, err := os.ReadFile(path)
	switch {
	case err == nil:
		if err := json.Unmarshal(data, &in); err != nil {
			return err
		}
	case errors.Is(err, os.ErrNotExist):
		in.Manifests = map[string]manifest{}
		in.Images = map[string]registry.Image{}
		names := []string{l.Spec.Shared.ConfigMap}
		for _, v := range l.Spec.Variants {
			names = append(names, v.Workload.ConfigMap)
		}
		for _, name := range names {
			m, err := l.manifest(ctx, name)
			if err != nil {
				return err
			}
			in.Manifests[name] = m
		}
		in.Mesh = map[string]string{}
		for _, v := range l.Spec.Variants {
			if v.EdgeMesh == "" || in.Mesh[v.EdgeMesh] != "" {
				continue
			}
			if in.Mesh[v.EdgeMesh], err = l.Pin(ctx, v.EdgeMesh); err != nil {
				return err
			}
		}
		for _, tag := range slices.Concat(l.Spec.Images.Present, l.Spec.Images.Absent) {
			image, err := l.Resolve(ctx, tag)
			if err != nil {
				return err
			}
			in.Images[tag] = image
		}
		if err := engine.SaveJSON(path, in); err != nil {
			return err
		}
	default:
		return err
	}
	l.inputs = &in
	return nil
}
