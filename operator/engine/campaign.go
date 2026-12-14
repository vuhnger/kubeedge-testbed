package engine

import (
	"context"
	"errors"
	"fmt"
	"math/rand/v2"
	"time"
)

type Spec struct {
	Start          time.Time  `json:"start"`
	Variants       []Variant  `json:"variants,omitempty"`
	Repetitions    int        `json:"repetitions"`
	Record         []string   `json:"record"`
	Run            []StepSpec `json:"run"`
	StepTimeout    string     `json:"stepTimeout"`
	Rest           string     `json:"rest,omitempty"`
	ReplaceInvalid bool       `json:"replaceInvalid"`
}

type Variant struct {
	Name string `json:"name"`
}
type StepSpec struct {
	Wait string `json:"wait"`
}

type Step interface{ Execute(context.Context) error }

type Wait time.Duration

func (wait Wait) Execute(ctx context.Context) error {
	timer := time.NewTimer(time.Duration(wait))
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

type Attempt struct {
	Window   time.Duration
	Number   int
	Variant  string
	Position int
}

type Status struct {
	Cause      string     `json:"cause,omitempty"`
	End        *time.Time `json:"end,omitempty"`
	StopReason string     `json:"stopReason,omitempty"`
	Phase      string     `json:"phase"`
	Start      time.Time  `json:"start"`
	Seed       int64      `json:"seed"`
	Folder     string     `json:"folder"`
	Attempt    int        `json:"attempt"`
	Variant    string     `json:"variant,omitempty"`
	Step       int        `json:"step"`
	Valid      int        `json:"valid"`
	Invalid    int        `json:"invalid"`
}

type Lab interface {
	Reset(context.Context, Attempt) error
	Start(context.Context, Attempt) error
	Collect(context.Context, Attempt) error
	Close(context.Context) error
}

type Runner struct {
	Revision, Image string
	Folder          string
	Lab             Lab
	Report          func(Status)
}

func (s Spec) order() []Attempt {
	variants := s.Variants
	if len(variants) == 0 {
		variants = []Variant{{}}
	}
	var order []Attempt
	for range s.Repetitions {
		for _, v := range variants {
			order = append(order, Attempt{Variant: v.Name})
		}
	}
	seed := uint64(s.Start.Unix())
	random := rand.New(rand.NewPCG(seed, 0))
	random.Shuffle(len(order), func(i, j int) { order[i], order[j] = order[j], order[i] })
	for i := range order {
		order[i].Position = i + 1
	}
	return order
}

func (s Spec) Validate() error {
	if len(s.Run) == 0 || s.Repetitions < 0 {
		return errors.New("expected steps and positive repetitions")
	}
	if _, err := s.steps(); err != nil {
		return err
	}
	if timeout, err := time.ParseDuration(s.StepTimeout); s.StepTimeout != "" && (err != nil || timeout <= 0) {
		return errors.New("expected positive step timeout")
	}
	if rest, err := time.ParseDuration(s.Rest); s.Rest != "" && (err != nil || rest < 0) {
		return errors.New("expected nonnegative rest")
	}
	return nil
}

func (s Spec) steps() ([]Step, error) {
	steps := make([]Step, 0, len(s.Run))
	for _, step := range s.Run {
		wait, err := time.ParseDuration(step.Wait)
		if err != nil || wait <= 0 {
			return nil, fmt.Errorf("invalid wait %q", step.Wait)
		}
		steps = append(steps, Wait(wait))
	}
	return steps, nil
}

type campaign struct {
	Runner
	*journal
	steps         []Step
	timeout, rest time.Duration
}

func (r Runner) Run(ctx context.Context, spec Spec) (Status, error) {
	journal, err := r.open(spec)
	if err != nil {
		return Status{}, err
	}
	c := campaign{Runner: r, journal: journal}
	if c.steps, err = c.Spec.steps(); err != nil {
		return c.Status, err
	}
	if c.timeout, err = time.ParseDuration(c.Spec.StepTimeout); err != nil {
		return c.Status, err
	}
	if c.rest, err = time.ParseDuration(c.Spec.Rest); err != nil {
		return c.Status, err
	}
	if c.Phase == "Measuring" || c.Phase == "Starting" {
		c.Cause = "operator interrupted"
		if err := c.finishMeasurement(c.At); err != nil {
			return c.Status, err
		}
	}
	for {
		if r.Report != nil {
			r.Report(c.Status)
		}
		if err := ctx.Err(); err != nil {
			return c.Status, err
		}
		if c.Phase == "Done" || c.Phase == "Blocked" {
			return c.Status, nil
		}
		if err := c.advance(ctx); err != nil {
			return c.Status, err
		}
	}
}

func (c *campaign) advance(ctx context.Context) error {
	a := Attempt{Number: c.Attempt, Variant: c.Variant, Position: c.Position}
	if c.End != nil && !c.MeasureStart.IsZero() {
		a.Window = c.End.Sub(c.MeasureStart)
	}
	limited, cancel := context.WithTimeout(ctx, c.timeout)
	defer cancel()
	switch c.Phase {
	case "Scheduled", "Resting":
		due := c.Start
		if c.Phase == "Resting" {
			due = c.RestUntil
		}
		if err := Wait(time.Until(due)).Execute(ctx); err != nil {
			return err
		}
		if c.ConsecutiveInvalid >= 3 || c.Attempt == len(c.Order) {
			return c.save("Closing")
		}
		next := c.Order[c.Attempt]
		c.Attempt++
		c.MeasureStart = time.Time{}
		c.Cause, c.Replacement, c.End, c.StopReason = "", 0, nil, ""
		c.Variant, c.Position, c.Step = next.Variant, next.Position, 0
		return c.save("Preparing")
	case "Preparing":
		if err := c.Lab.Reset(limited, a); err != nil {
			if err := c.failure(ctx, err); err != nil {
				return err
			}
			return c.complete()
		}
		return c.save("Starting")
	case "Starting":
		if err := c.Lab.Start(limited, a); err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			c.Cause = err.Error()
			return c.finishMeasurement(time.Now().UTC())
		}
		c.MeasureStart = time.Now().UTC()
		c.Step = 1
		return c.save("Measuring")
	case "Measuring":
		if err := c.steps[c.Step-1].Execute(ctx); err != nil {
			return err
		}
		if c.Step == len(c.steps) {
			return c.finishMeasurement(time.Now().UTC())
		}
		c.Step++
		return c.save("Measuring")
	case "Collecting":
		if err := c.failure(ctx, c.Lab.Collect(limited, a)); err != nil {
			return err
		}
		return c.save("Resetting")
	case "Resetting":
		if err := c.failure(ctx, c.Lab.Reset(limited, a)); err != nil {
			return err
		}
		return c.complete()
	case "Closing":
		if err := c.Lab.Close(limited); err != nil {
			return err
		}
		if c.ConsecutiveInvalid >= 3 {
			return c.save("Blocked")
		}
		return c.save("Done")
	default:
		return fmt.Errorf("unknown phase %s", c.Phase)
	}
}

func (c *campaign) finishMeasurement(end time.Time) error {
	c.End = &end
	c.StopReason = "completed"
	if c.Cause != "" {
		c.StopReason = c.Cause
	}
	return c.save("Collecting")
}

type Unaccounted struct{ Err error }

func (e Unaccounted) Error() string { return e.Err.Error() }
func (e Unaccounted) Unwrap() error { return e.Err }

func (c *campaign) failure(ctx context.Context, err error) error {
	if err == nil {
		return nil
	}
	if ctx.Err() != nil {
		return ctx.Err()
	}
	newFailure := c.Cause == ""
	if newFailure {
		c.Cause = err.Error()
	}
	var unavailable Unaccounted
	if errors.As(err, &unavailable) {
		if !newFailure {
			return err
		}
		return errors.Join(err, c.save(c.Phase))
	}
	return nil
}

func (c *campaign) complete() error {
	if c.Cause == "" {
		c.Valid++
		c.ConsecutiveInvalid = 0
	} else {
		c.Invalid++
		c.ConsecutiveInvalid++
		if c.Spec.ReplaceInvalid && c.ConsecutiveInvalid < 3 {
			random := rand.New(rand.NewPCG(uint64(c.Seed), uint64(c.Attempt)))
			c.Replacement = c.Attempt + 1 + random.IntN(len(c.Order)-c.Attempt+1)
		}
	}
	c.RestUntil = time.Now().UTC().Add(c.rest)
	if err := c.save("Resting"); err != nil {
		return err
	}
	c.insertReplacement()
	return nil
}
