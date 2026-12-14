package routers

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestClientLogRequiresEverySlotAndACompleteDrain(t *testing.T) {
	first := `{"client":"edge-1","seq":0,"mono_ms":0,"sent":"2026-12-14T12:00:00Z","outcome":"timeout","latency_ms":2000,"lag_ms":0}` + "\n"
	second := strings.NewReplacer(`"seq":0`, `"seq":1`, `"mono_ms":0`, `"mono_ms":100`).Replace(first)
	final := `{"client":"edge-1","final":true,"slots":2,"dropped":0,"completed":2}` + "\n"
	path := filepath.Join(t.TempDir(), "log")
	for name, data := range map[string]string{"out of order": second + first + final, "missing": first + final, "duplicate": first + first + final, "no drain": first + second, "early drain": final + first + second, "other": strings.Replace(first, "edge-1", "other", 1) + second + final, "dropped": first + second + strings.Replace(final, `"dropped":0`, `"dropped":1`, 1)} {
		if err := os.WriteFile(path, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
		if err := checkRequests(path, "edge-1"); (err == nil) != (name == "out of order") {
			t.Error(name, err)
		}
	}
}
