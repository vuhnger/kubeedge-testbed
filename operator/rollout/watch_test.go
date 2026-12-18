package rollout

import (
	"context"
	v1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/watch"
	"k8s.io/client-go/kubernetes/fake"
	kt "k8s.io/client-go/testing"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestStartAPI(t *testing.T) {
	t.Run("expired history", func(t *testing.T) {
		dir := t.TempDir()
		api := fake.NewSimpleClientset()
		subscription := watch.NewRaceFreeFake()
		api.PrependWatchReactor("pods", func(action kt.Action) (bool, watch.Interface, error) {
			return true, subscription, nil
		})
		data := make(chan struct{}, 1)
		api.PrependReactor("list", "pods", func(action kt.Action) (bool, runtime.Object, error) {
			select {
			case data <- struct{}{}:
			default:
			}
			return false, nil, nil
		})
		ctx, stop := context.WithTimeout(t.Context(), 5*time.Second)
		defer stop()
		rec, err := startAPI(ctx, api, dir)
		if err != nil {
			t.Fatal(err)
		}
		<-data
		subscription.Error(&meta.Status{Code: 410, Reason: meta.StatusReasonExpired})
		select {
		case <-data:
		case <-ctx.Done():
			t.Fatal("no relist")
		}
		if err := rec.close(); err == nil || !strings.Contains(err.Error(), "gap") {
			t.Fatal(err)
		}
		raw, err := os.ReadFile(filepath.Join(dir, "pods.jsonl"))
		if err != nil || !strings.Contains(string(raw), "GAP") || strings.Count(string(raw), "LIST") < 2 {
			t.Fatalf("%s %v", raw, err)
		}
	})

	t.Run("convergence", func(t *testing.T) {
		api := fake.NewSimpleClientset()
		dir := t.TempDir()
		ctx, stop := context.WithTimeout(t.Context(), 4*time.Second)
		defer stop()
		rec, err := startAPI(ctx, api, dir)
		if err != nil {
			t.Fatal(err)
		}
		defer func() {
			if err := rec.close(); err != nil {
				t.Error(err)
			}
		}()
		if err := rec.begin([]string{"a"}, "old", "new", "campaign"); err != nil {
			t.Fatal(err)
		}
		p := webPod("a", "new", true)
		p.Name = "web-1"
		p.Namespace = "default"
		p.Status.Phase = v1.PodRunning
		at := time.Now()
		if _, err := api.CoreV1().Pods("default").Create(ctx, p, meta.CreateOptions{}); err != nil {
			t.Fatal(err)
		}
		reason, err := rec.wait(ctx, at, time.Millisecond, 2*time.Second)
		if err != nil || reason != "converged" {
			t.Fatal(reason, err)
		}
	})
}
