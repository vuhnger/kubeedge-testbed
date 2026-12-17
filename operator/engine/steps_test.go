package engine_test

import (
	"context"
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

func TestNonConvergenceIsAnOutcomeAndNeverReplaced(t *testing.T) {
	l := &rolloutLab{}
	runner := engine.Runner{Folder: t.TempDir(), Lab: l}
	status, err := runner.Run(t.Context(), rollout())
	if err != nil || status.Valid != 1 || status.Invalid != 0 || status.StopReason != "limit" || l.calls != 1 || l.collections != 1 {
		t.Fatalf("%+v %v %+v", status, err, l)
	}
}

func TestProbeSettingsBoundTheLoad(t *testing.T) {
	for _, settings := range []engine.StartClients{{Image: "probe", Interval: "1ns", Deadline: "2s"}, {Image: "probe", Interval: "100ms", Deadline: "3s"}} {
		spec := rollout()
		spec.Images.Present = append(spec.Images.Present, settings.Image)
		spec.Run[1] = engine.StepSpec{StartClients: &settings}
		spec.Record = append(spec.Record, "clients")
		if spec.Validate() == nil {
			t.Error(settings)
		}
	}
}

func TestCalibrationIsNeverCountedAsAValidMeasurement(t *testing.T) {
	spec := rollout()
	spec.CalibrationOnly = true
	runner := engine.Runner{Folder: t.TempDir(), Lab: &rolloutLab{}}
	status, err := runner.Run(t.Context(), spec)
	if err != nil || status.Calibrated != 1 || status.Valid != 0 || status.Invalid != 0 || status.Phase != "Done" {
		t.Fatal(status, err)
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
	if err := withCut("150s", 3).Validate(); err != nil {
		t.Fatal(err)
	}
	unrecorded := withCut("150s", 3)
	unrecorded.Record = []string{"api"}
	for name, spec := range map[string]engine.Spec{
		"no cut recorder":   unrecorded,
		"zero length":       withCut("0s", 3),
		"partial second":    withCut("1500ms", 3),
		"over ten minutes":  withCut("601s", 3),
		"missing length":    withCut("", 3),
		"cut before patch":  withCut("150s", 2),
		"length, no step":   func() engine.Spec { s := rollout(); s.Variants[0].Cut = "150s"; return s }(),
		"invalid, no step":  func() engine.Spec { s := rollout(); s.Variants[0].Cut = "601s"; return s }(),
		"cut after waiting": withCut("150s", 4),
	} {
		if spec.Validate() == nil {
			t.Errorf("accepted %s", name)
		}
	}
}
