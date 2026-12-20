package rollout

import (
	"context"
	"io"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
)

type commandLog struct {
	mutex    sync.Mutex
	commands []string
}

type recordingRouter struct {
	name string
	log  *commandLog
}

func (r recordingRouter) Command(_ context.Context, script string) (string, error) {
	r.log.mutex.Lock()
	defer r.log.mutex.Unlock()
	r.log.commands = append(r.log.commands, r.name+": "+script)
	return "", nil
}

func (recordingRouter) CopyRange(context.Context, string, int64, int64, io.Writer) error {
	return nil
}

func TestCut(t *testing.T) {
	log := &commandLog{}
	nodes := map[string]routers.Router{}
	for _, name := range []string{"edge-1", "edge-2", "edge-3"} {
		nodes[name] = recordingRouter{name: name, log: log}
	}
	routerLab := routers.NewLab(t.TempDir(), "uid", []string{"cut"}, nodes)
	lab := Lab{Cut: routerLab.Cut, Spec: engine.Spec{Variants: []engine.Variant{
		{Name: "deployment-150s", Cut: "150s"},
		{Name: "deployment"},
		{Name: "deployment-control", Cut: "0s"},
		{Name: "daemonset-150s-lag15", Cut: "150s", Lag: "15s"},
	}}}
	cut := engine.StepSpec{Cut: &engine.Cut{}}
	if _, err := lab.RunStep(t.Context(), engine.Attempt{Number: 4, Variant: "deployment-150s"}, cut); err != nil {
		t.Fatal(err)
	}
	slices.Sort(log.commands)
	want := []string{"edge-1: cut uid-4 150", "edge-2: cut uid-4 150", "edge-3: cut uid-4 150"}
	if !slices.Equal(log.commands, want) {
		t.Fatalf("cut commands %q, want %q", log.commands, want)
	}
	log.commands = nil
	if _, err := lab.RunStep(t.Context(), engine.Attempt{Number: 5, Variant: "deployment"}, cut); err == nil || len(log.commands) > 0 {
		t.Fatalf("cut a variant without length: %v %q", err, log.commands)
	}
	if _, err := lab.RunStep(t.Context(), engine.Attempt{Number: 6, Variant: "deployment-control"}, cut); err != nil || len(log.commands) > 0 {
		t.Fatalf("cut a control: %v %q", err, log.commands)
	}
	if err := (&routers.Lab{}).Cut(t.Context(), engine.Attempt{Number: 1}, time.Second, time.Second); err != nil {
		t.Fatalf("cut without routers: %v", err)
	}
	for number, want := range map[int][]string{
		7: {"edge-1: cut uid-7 165", "edge-2: cut uid-7 150", "edge-3: cut uid-7 150"},
		8: {"edge-1: cut uid-8 150", "edge-2: cut uid-8 165", "edge-3: cut uid-8 150"},
		9: {"edge-1: cut uid-9 150", "edge-2: cut uid-9 150", "edge-3: cut uid-9 165"},
	} {
		log.commands = nil
		if _, err := lab.RunStep(t.Context(), engine.Attempt{Number: number, Variant: "daemonset-150s-lag15"}, cut); err != nil {
			t.Fatal(err)
		}
		slices.Sort(log.commands)
		if !slices.Equal(log.commands, want) {
			t.Errorf("attempt %d: cut commands %q, want %q", number, log.commands, want)
		}
	}
}
