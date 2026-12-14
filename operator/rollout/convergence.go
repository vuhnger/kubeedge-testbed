package rollout

import (
	v1 "k8s.io/api/core/v1"
	"time"
)

type reversal struct {
	Node string    `json:"node"`
	At   time.Time `json:"at"`
}

type convergence struct {
	nodes         []string
	old, new, uid string
	First         map[string]time.Time `json:"first"`
	Together      *time.Time           `json:"together"`
	Reversals     []reversal           `json:"reversals"`
	Final         map[string]bool      `json:"final"`
}

func newConvergence(nodes []string, old, next, uid string) *convergence {
	return &convergence{nodes: nodes, old: old, new: next, uid: uid, First: make(map[string]time.Time), Final: make(map[string]bool)}
}

func ready(p *v1.Pod) bool {
	if p.DeletionTimestamp != nil {
		return false
	}
	for _, cond := range p.Status.Conditions {
		if cond.Type == v1.PodReady {
			return cond.Status == v1.ConditionTrue
		}
	}
	return false
}

func (c *convergence) observe(at time.Time, pods []*v1.Pod) {
	old, next := map[string]bool{}, map[string]bool{}
	for _, p := range pods {
		if p.Labels["app"] != "web" || p.Labels[owner] != c.uid {
			continue
		}
		for _, container := range p.Spec.Containers {
			if container.Name != "web" {
				continue
			}
			if container.Image == c.old {
				old[p.Spec.NodeName] = true
			}
			if container.Image == c.new && ready(p) {
				next[p.Spec.NodeName] = true
			}
		}
	}
	all := true
	for _, node := range c.nodes {
		ok := next[node] && !old[node]
		if ok && c.First[node].IsZero() {
			c.First[node] = at
		}
		if !ok && c.Final[node] {
			c.Reversals = append(c.Reversals, reversal{node, at})
		}
		c.Final[node] = ok
		all = all && ok
	}
	if all && c.Together == nil {
		c.Together = &at
	}
}

func (c *convergence) window(applied time.Time, then, limit time.Duration) (time.Time, string) {
	deadline := applied.Add(limit)
	if len(c.First) == len(c.nodes) {
		var last time.Time
		for _, at := range c.First {
			if at.After(last) {
				last = at
			}
		}
		if end := last.Add(then); end.Before(deadline) {
			return end, "converged"
		}
	}
	return deadline, "limit"
}
