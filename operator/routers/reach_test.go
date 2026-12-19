package routers_test

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"github.com/vuhnger/kubeedge-testbed/operator/routers"
)

func TestReach(t *testing.T) {
	const (
		host  = `-A KUBE-PORTALS-HOST -d 10.43.245.161/32 -p tcp -m comment --comment "default/web:http-web" -m tcp --dport 80 -j DNAT --to-destination 169.254.96.16:39777`
		pod   = `-A KUBE-PORTALS-CONTAINER -d 10.43.245.161/32 -p tcp -m comment --comment "default/web:http-web" -m tcp --dport 80 -j DNAT --to-destination 169.254.96.16:39777`
		stale = `-A KUBE-PORTALS-CONTAINER -d 10.43.7.9/32 -p tcp -m comment --comment "default/web:http-web" -m tcp --dport 80 -j DNAT --to-destination 169.254.96.16:41000`
		web   = host + "\n" + pod
	)
	newReachRouter := func(name, rules, curl string) *router {
		r := newRouter(t, name)
		for file, contents := range map[string]string{"nat-rules": rules + "\n", "curl": curl} {
			if err := os.WriteFile(filepath.Join(r.root, file), []byte(contents), 0755); err != nil {
				t.Fatal(err)
			}
		}
		return r
	}
	answers := "#!/bin/sh\necho \"$@\" > requested"
	for name, tc := range map[string]struct {
		rules, curl string
		failing     string
	}{
		"answer":      {web, answers, ""},
		"stale rule":  {stale + "\n" + web, answers, ""},
		"only stale":  {stale, answers, "edge-2: "},
		"no pod rule": {host, answers, "edge-2: "},
		"no rule":     {"", answers, "edge-2: "},
		"no answer":   {web, "#!/bin/sh\nexit 28", "edge-2: "},
	} {
		t.Run(name, func(t *testing.T) {
			first := newReachRouter("edge-1", web, answers)
			second := newReachRouter("edge-2", tc.rules, tc.curl)
			lab := routers.NewLab(t.TempDir(), "uid", []string{"api"}, map[string]routers.Router{"edge-1": first, "edge-2": second})

			err := lab.Reach(t.Context(), engine.Attempt{Number: 1}, "10.43.245.161")

			if tc.failing == "" && err != nil {
				t.Fatalf("Reach = %v, want nil", err)
			}
			if tc.failing != "" && (err == nil || !strings.Contains(err.Error(), tc.failing) || strings.Contains(err.Error(), "edge-1")) {
				t.Fatalf("Reach = %v, want an error from edge-2 alone", err)
			}
			if data, err := os.ReadFile(filepath.Join(first.root, "requested")); err != nil || !strings.Contains(string(data), "http://169.254.96.16:39777/") {
				t.Fatalf("edge-1 requested %q, %v", data, err)
			}
		})
	}
}
