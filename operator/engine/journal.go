package engine

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"time"
)

type inputs struct {
	Generator string
	Spec      Spec
	Order     []Attempt
	Revision  string
	Image     string
}

type event struct {
	MeasureStart       time.Time
	Replacement        int
	ConsecutiveInvalid int
	Status
	At        time.Time
	Position  int
	RestUntil time.Time
}

type journal struct {
	event
	inputs
	path    string
	entries int
}

func WriteFile(path string, data []byte) error {
	file, err := os.CreateTemp(filepath.Dir(path), ".pending-")
	if err != nil {
		return err
	}
	defer func() { _ = os.Remove(file.Name()) }()
	if _, err := file.Write(data); err != nil {
		return errors.Join(err, file.Close())
	}
	return Publish(file, path)
}

func Publish(file *os.File, path string) error {
	if err := errors.Join(file.Sync(), file.Close()); err != nil {
		return err
	}
	if err := os.Rename(file.Name(), path); err != nil {
		return err
	}
	dir, err := os.Open(filepath.Dir(path))
	if err != nil {
		return err
	}
	return errors.Join(dir.Sync(), dir.Close())
}

func saveJSON(path string, value any) error {
	data, err := json.Marshal(value)
	if err != nil {
		return err
	}
	return WriteFile(path, append(data, '\n'))
}

func (j *journal) nextPath() string {
	return filepath.Join(j.path, fmt.Sprintf("%08d.json", j.entries+1))
}

func (r Runner) open(spec Spec) (*journal, error) {
	j := &journal{path: filepath.Join(r.Folder, "journal")}
	if err := os.MkdirAll(j.path, 0700); err != nil {
		return nil, err
	}
	path := filepath.Join(r.Folder, "campaign.json")
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		if spec.Start.IsZero() {
			spec.Start = time.Now().UTC()
		}
		if spec.Repetitions == 0 {
			spec.Repetitions = 1
		}
		if spec.StepTimeout == "" {
			spec.StepTimeout = "5m"
		}
		if spec.Rest == "" {
			spec.Rest = "0s"
		}
		j.inputs = inputs{Spec: spec, Revision: r.Revision, Image: r.Image, Generator: "math/rand/v2 PCG " + runtime.Version()}
	} else if err != nil {
		return nil, err
	} else if err := json.Unmarshal(data, &j.inputs); err != nil {
		return nil, err
	}
	if len(j.Spec.Run) == 0 || j.Spec.Repetitions < 1 {
		return nil, errors.New("expected steps and positive repetitions")
	}
	if _, err := j.Spec.steps(); err != nil {
		return nil, err
	}
	if timeout, err := time.ParseDuration(j.Spec.StepTimeout); err != nil || timeout <= 0 {
		return nil, errors.New("expected positive step timeout")
	}
	if rest, err := time.ParseDuration(j.Spec.Rest); err != nil || rest < 0 {
		return nil, errors.New("expected nonnegative rest")
	}
	if errors.Is(err, fs.ErrNotExist) {
		j.Order = j.Spec.order()
		if err := saveJSON(path, j.inputs); err != nil {
			return nil, err
		}
	}
	j.Status = Status{Start: j.Spec.Start, Seed: j.Spec.Start.Unix(), Folder: r.Folder, Phase: "Scheduled"}
	for {
		data, err := os.ReadFile(j.nextPath())
		if errors.Is(err, fs.ErrNotExist) {
			return j, nil
		}
		if err != nil {
			return nil, err
		}
		var next event
		if err := json.Unmarshal(data, &next); err != nil {
			return nil, fmt.Errorf("%s: %w", j.nextPath(), err)
		}
		j.event = next
		j.insertReplacement()
		j.entries++
	}
}

func (j *journal) save(phase string) error {
	j.At = time.Now().UTC()
	j.Phase = phase
	if err := saveJSON(j.nextPath(), j.event); err != nil {
		return err
	}
	j.entries++
	return nil
}

func (j *journal) insertReplacement() {
	if j.Phase == "Resting" && j.Replacement != 0 {
		j.Order = slices.Insert(j.Order, j.Replacement-1, j.Order[j.Attempt-1])
	}
}
