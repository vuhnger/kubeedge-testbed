package engine

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"time"
)

type Reference struct {
	ConfigMap string `json:"configMap"`
}
type Images struct {
	Present []string `json:"present"`
	Absent  []string `json:"absent"`
}
type Deploy struct{}
type StartClients struct {
	Image    string `json:"image"`
	Interval string `json:"interval"`
	Deadline string `json:"deadline"`
}
type PatchImage struct {
	Container string `json:"container"`
	Image     string `json:"image"`
}
type WaitUntil struct {
	Condition string `json:"condition"`
	Then      string `json:"then"`
	Limit     string `json:"limit"`
}
type Cut struct{}
type StepSpec struct {
	Deploy       *Deploy       `json:"deploy,omitempty"`
	StartClients *StartClients `json:"startClients,omitempty"`
	Wait         string        `json:"wait,omitempty"`
	PatchImage   *PatchImage   `json:"patchImage,omitempty"`
	Cut          *Cut          `json:"cut,omitempty"`
	WaitUntil    *WaitUntil    `json:"waitUntil,omitempty"`
}
type StepRunner interface {
	RunStep(context.Context, Attempt, StepSpec) (string, error)
}

func positive(value string) bool {
	duration, err := time.ParseDuration(value)
	return err == nil && duration > 0
}

func (s StepSpec) validate() error {
	count := 0
	for _, set := range []bool{s.Wait != "", s.Deploy != nil, s.StartClients != nil, s.PatchImage != nil, s.Cut != nil, s.WaitUntil != nil} {
		if set {
			count++
		}
	}
	if count != 1 {
		return errors.New("choose one operation per step")
	}
	if s.Wait != "" && !positive(s.Wait) {
		return fmt.Errorf("invalid wait %q", s.Wait)
	}
	if c := s.StartClients; c != nil {
		interval, ierr := time.ParseDuration(c.Interval)
		deadline, derr := time.ParseDuration(c.Deadline)
		if c.Image == "" || ierr != nil || derr != nil || interval < 100*time.Millisecond || deadline <= 0 || deadline > 2*time.Second {
			return errors.New("client needs an image, an interval of at least 100ms and a positive deadline of at most 2s")
		}
	}
	if w := s.WaitUntil; w != nil && (w.Condition != "converged" || !positive(w.Then) || !positive(w.Limit)) {
		return errors.New("invalid convergence window")
	}
	return nil
}

func (s Spec) validateDeploy() error {
	if len(s.Variants) == 0 || s.Shared.ConfigMap == "" {
		return errors.New("deploy with variants and a shared service")
	}
	for _, v := range s.Variants {
		if v.Workload.ConfigMap == "" {
			return errors.New("variant has no workload")
		}
	}
	return nil
}

func (s Spec) validateRun() error {
	var deployed, clients, patched, cut, finished bool
	for i, step := range s.Run {
		if err := step.validate(); err != nil {
			return fmt.Errorf("step %d: %w", i+1, err)
		}
		cutAfterPatch := step.Cut != nil && !cut && i > 0 && s.Run[i-1].PatchImage != nil
		if step.Cut != nil && !cutAfterPatch {
			return errors.New("cut once, directly after patchImage")
		}
		if finished || (patched && step.WaitUntil == nil && !cutAfterPatch) {
			return errors.New("end the run with waitUntil after patchImage")
		}
		switch {
		case step.Cut != nil:
			cut = true
		case step.Deploy != nil:
			if deployed {
				return errors.New("deploy only once")
			}
			deployed = true
		case step.StartClients != nil:
			if !deployed || clients || !slices.Contains(s.Images.Present, step.StartClients.Image) {
				return errors.New("start clients once after deploy with a present image")
			}
			clients = true
		case step.PatchImage != nil:
			if !deployed || !s.validPatch(step.PatchImage) {
				return errors.New("patch a deployed container to an absent image with the API recorder")
			}
			patched = true
		case step.WaitUntil != nil:
			if !patched {
				return errors.New("waitUntil needs a patch")
			}
			finished = true
		}
	}
	if deployed != finished {
		return errors.New("incomplete rollout")
	}
	if clients != slices.Contains(s.Record, "clients") {
		return errors.New("startClients and clients recorder must be used together")
	}
	if cut != slices.Contains(s.Record, "cut") {
		return errors.New("cut step and cut recorder must be used together")
	}
	if slices.Contains(s.Record, "edgemesh") && !slices.Contains(s.Record, "api") {
		return errors.New("the edgemesh recorder needs the api recorder")
	}
	if slices.ContainsFunc(s.Variants, func(v Variant) bool { return v.EdgeMesh == "" }) && slices.ContainsFunc(s.Variants, func(v Variant) bool { return v.EdgeMesh != "" }) {
		return errors.New("name an EdgeMesh image in every variant or in none")
	}
	if s.RestartEdgeCore && !slices.ContainsFunc(s.Variants, func(v Variant) bool { return v.EdgeMesh != "" }) {
		return errors.New("restartEdgeCore restarts EdgeCore before the agents, so name an EdgeMesh image in the variants")
	}
	if !deployed && slices.ContainsFunc(s.Variants, func(v Variant) bool { return v.EdgeMesh != "" }) {
		return errors.New("an EdgeMesh image needs a deploy step")
	}
	for _, v := range s.Variants {
		if err := v.validateCut(cut); err != nil {
			return err
		}
	}
	if deployed {
		return s.validateDeploy()
	}
	return nil
}

func (v Variant) validateCut(cut bool) error {
	length, err := time.ParseDuration(v.Cut)
	invalidLength := cut && (err != nil || length < 0 || length > 10*time.Minute || length%time.Second != 0)
	unexpectedLength := !cut && v.Cut != ""
	if invalidLength || unexpectedLength {
		return fmt.Errorf("variant %s: give a cut length of whole seconds up to 10m, or 0s for no cut, exactly when the run has a cut step", v.Name)
	}
	if v.Lag == "" {
		return nil
	}
	lag, err := time.ParseDuration(v.Lag)
	if err != nil || lag < 0 || lag%time.Second != 0 || length == 0 || lag > 10*time.Minute-length {
		return fmt.Errorf("variant %s: give a lag of whole seconds only with a cut, and keep the cut and lag within 10m", v.Name)
	}
	return nil
}

func (s Spec) validPatch(patch *PatchImage) bool {
	return patch.Container != "" && slices.Contains(s.Images.Absent, patch.Image) && slices.Contains(s.Record, "api")
}

func (c *campaign) measure(ctx, limited context.Context, a Attempt) error {
	step := c.Spec.Run[c.Step-1]
	var err error
	if step.Wait != "" {
		duration, _ := time.ParseDuration(step.Wait)
		err = Wait(duration).Execute(ctx)
	} else if runner, ok := c.Lab.(StepRunner); ok {
		if step.WaitUntil != nil {
			limited = ctx
		}
		c.StopReason, err = runner.RunStep(limited, a, step)
	} else {
		err = errors.New("lab has no step runner")
	}
	if ctx.Err() != nil {
		return ctx.Err()
	}
	if err != nil {
		c.Cause = err.Error()
	}
	if err != nil || c.Step == len(c.Spec.Run) {
		return c.finishMeasurement(time.Now().UTC())
	}
	c.Step++
	return c.save("Measuring")
}
