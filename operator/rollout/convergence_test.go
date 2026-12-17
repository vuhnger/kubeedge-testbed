package rollout

import (
	v1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"testing"
	"time"
)

func webPod(node, image string, ready bool) *v1.Pod {
	p := &v1.Pod{ObjectMeta: meta.ObjectMeta{UID: types.UID(node + image), Labels: map[string]string{"app": "web", owner: "campaign"}}, Spec: v1.PodSpec{NodeName: node, Containers: []v1.Container{{Name: "web", Image: image}}}}
	if ready {
		p.Status.Conditions = []v1.PodCondition{{Type: v1.PodReady, Status: v1.ConditionTrue}}
	}
	return p
}

func TestConvergence_observe(t *testing.T) {
	t.Run("first convergence", func(t *testing.T) {
		t0 := time.Now()
		c := newConvergence([]string{"a", "b"}, "old", "new", "campaign")
		old := webPod("a", "old", false)
		old.DeletionTimestamp = &meta.Time{Time: t0}
		c.observe(t0, []*v1.Pod{old, webPod("a", "new", true), webPod("b", "new", false)})
		if len(c.First) != 0 {
			t.Fatal(c)
		}
		c.observe(t0.Add(time.Second), []*v1.Pod{webPod("a", "new", true)})
		c.observe(t0.Add(2*time.Second), []*v1.Pod{webPod("b", "new", true)})
		if !c.First["a"].Equal(t0.Add(time.Second)) || len(c.Reversals) != 1 || c.Together != nil {
			t.Fatal(c)
		}
		if end, reason := c.window(t0, time.Second, 10*time.Second); !end.Equal(t0.Add(3*time.Second)) || reason != "converged" {
			t.Fatal(end, reason)
		}
		c.observe(t0.Add(4*time.Second), []*v1.Pod{webPod("a", "new", true), webPod("b", "new", true)})
		if c.Together == nil || !c.Together.Equal(t0.Add(4*time.Second)) || !c.First["a"].Equal(t0.Add(time.Second)) {
			t.Fatal(c)
		}
		if end, reason := c.window(t0, 20*time.Second, 10*time.Second); !end.Equal(t0.Add(10*time.Second)) || reason != "limit" {
			t.Fatal(end, reason)
		}
	})

	t.Run("unrelated pods", func(t *testing.T) {
		c := newConvergence([]string{"a"}, "old", "new", "campaign")
		other := webPod("a", "new", true)
		other.Labels[owner] = "other"
		c.observe(time.Now(), []*v1.Pod{other})
		if len(c.First) > 0 {
			t.Fatal("accepted foreign ready pod")
		}
		other.Spec.Containers[0].Image = "old"
		c.observe(time.Now(), []*v1.Pod{other, webPod("a", "new", true)})
		if len(c.First) != 1 {
			t.Fatal("foreign old pod prevented convergence")
		}
	})
}
