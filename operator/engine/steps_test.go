package engine_test

import (
	"context"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"testing"
)

type rolloutLab struct {
	lab
	calls int
}

func (l *rolloutLab) RunStep(ctx context.Context, a engine.Attempt, step engine.StepSpec) (string, error) {
	if step.PatchImage != nil {
		l.calls++
	}
	if step.WaitUntil != nil {
		return "limit", nil
	}
	return "", nil
}

func rollout() engine.Spec {
	return engine.Spec{
		Variants: []engine.Variant{{Name: "d", Workload: engine.Reference{ConfigMap: "web-deployment"}}},
		Shared:   engine.Reference{ConfigMap: "web-service"},
		Images:   engine.Images{Present: []string{"registry.cloud:5000/web:v1"}, Absent: []string{"registry.cloud:5000/web:v2"}},
		Record:   []string{"api"}, ReplaceInvalid: true,
		Run: []engine.StepSpec{{Deploy: &engine.Deploy{}}, {Wait: "1ms"}, {PatchImage: &engine.PatchImage{Container: "web", Image: "registry.cloud:5000/web:v2"}}, {WaitUntil: &engine.WaitUntil{Condition: "converged", Then: "1s", Limit: "2s"}}},
	}
}

func TestSpec_Validate(t *testing.T) {
	for _, settings := range []engine.StartClients{{Image: "probe", Interval: "1ns", Deadline: "2s"}, {Image: "probe", Interval: "100ms", Deadline: "3s"}} {
		spec := rollout()
		spec.Images.Present = append(spec.Images.Present, settings.Image)
		spec.Run[1] = engine.StepSpec{StartClients: &settings}
		spec.Record = append(spec.Record, "clients")
		if spec.Validate() == nil {
			t.Error(settings)
		}
	}
	spec := rollout()
	spec.Record = append(spec.Record, "edgemesh")
	if err := spec.Validate(); err != nil {
		t.Fatal(err)
	}
	idle := engine.Spec{Record: []string{"edgemesh"}, Run: []engine.StepSpec{{Wait: "1s"}}}
	if idle.Validate() == nil {
		t.Fatal("accepted edgemesh without api")
	}
}

func TestCut(t *testing.T) {
	withCut := func(cut string, position int) engine.Spec {
		spec := rollout()
		spec.Variants[0].Cut = cut
		spec.Record = append(spec.Record, "cut")
		spec.Run = append(spec.Run[:position], append([]engine.StepSpec{{Cut: &engine.Cut{}}}, spec.Run[position:]...)...)
		return spec
	}
	lagged := func(cut, lag string) engine.Spec {
		spec := withCut(cut, 3)
		spec.Variants[0].Lag = lag
		return spec
	}
	for _, length := range []string{"150s", "0s"} {
		if err := withCut(length, 3).Validate(); err != nil {
			t.Fatal(length, err)
		}
	}
	for _, lag := range []string{"15s", "0s"} {
		if err := lagged("150s", lag).Validate(); err != nil {
			t.Fatal(lag, err)
		}
	}
	unrecorded := withCut("150s", 3)
	unrecorded.Record = []string{"api"}
	for name, spec := range map[string]engine.Spec{
		"no cut recorder":   unrecorded,
		"negative length":   withCut("-1s", 3),
		"partial second":    withCut("1500ms", 3),
		"over ten minutes":  withCut("601s", 3),
		"missing length":    withCut("", 3),
		"cut before patch":  withCut("150s", 2),
		"length, no step":   func() engine.Spec { s := rollout(); s.Variants[0].Cut = "150s"; return s }(),
		"invalid, no step":  func() engine.Spec { s := rollout(); s.Variants[0].Cut = "601s"; return s }(),
		"cut after waiting": withCut("150s", 4),
		"negative lag":      lagged("150s", "-1s"),
		"partial lag":       lagged("150s", "1500ms"),
		"lag past limit":    lagged("590s", "11s"),
		"lag, no cut":       lagged("0s", "15s"),
		"invalid lag":       lagged("150s", "soon"),
		"overflowing lag":   lagged("150s", "2562047h"),
		"lag, no step":      func() engine.Spec { s := rollout(); s.Variants[0].Lag = "15s"; return s }(),
	} {
		if spec.Validate() == nil {
			t.Errorf("accepted %s", name)
		}
	}
}

func TestEdgeMesh(t *testing.T) {
	const stock, patched = "registry.cloud:5000/edgemesh-agent:v1.17.0", "registry.cloud:5000/edgemesh-agent:v1.17.0-dial"
	withImages := func(images ...string) engine.Spec {
		spec := rollout()
		spec.Variants = nil
		for i, image := range images {
			spec.Variants = append(spec.Variants, engine.Variant{Name: fmt.Sprint("v", i), Workload: engine.Reference{ConfigMap: "web-daemonset"}, EdgeMesh: image})
		}
		return spec
	}
	for name, spec := range map[string]engine.Spec{"all": withImages(stock, patched), "none": withImages("", "")} {
		if err := spec.Validate(); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
	withRestart := func(images ...string) engine.Spec {
		spec := withImages(images...)
		spec.RestartEdgeCore = true
		return spec
	}
	if err := withRestart(stock, patched).Validate(); err != nil {
		t.Errorf("restart with images: %v", err)
	}
	for name, spec := range map[string]engine.Spec{"restart, no image": withRestart("", ""), "some": withImages(stock, ""), "first only": withImages("", patched), "no deploy": func() engine.Spec {
		s := withImages(stock, patched)
		s.Run = []engine.StepSpec{{Wait: "1s"}}
		return s
	}()} {
		if spec.Validate() == nil {
			t.Errorf("accepted %s", name)
		}
	}
}
