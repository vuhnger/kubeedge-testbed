package routers

import (
	"context"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
	"os"
	"time"
)

func (l *Lab) Prepare(ctx context.Context, a engine.Attempt, images map[string]registry.Image) error {
	cold := images[registry.Next]
	commands := []string{"warm web " + images[registry.Old].Manifest}
	if client, ok := images[registry.Client]; ok {
		commands = append(commands, "warm client "+client.Manifest)
	}
	commands = append(commands, "evict "+cold.Manifest, fmt.Sprintf("absent %s %s %s", cold.Layer, cold.Snapshot, cold.Config))
	return l.each(a, func(r recording) error {
		if err := os.MkdirAll(r.folder, 0700); err != nil {
			return err
		}
		for _, cmd := range commands {
			if _, err := r.Command(ctx, cmd); err != nil {
				return fmt.Errorf("%s: %w", cmd, err)
			}
		}
		prefix := "prepared"
		if a.Window > 0 {
			prefix = "reset"
		}
		return engine.SaveJSON(r.path(prefix), map[string]any{"at": time.Now().UTC(), "checks": commands})
	})
}
