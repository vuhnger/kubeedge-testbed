package rollout

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	v1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/apimachinery/pkg/watch"
	"k8s.io/client-go/kubernetes"
)

type apiRecorder struct {
	dir         string
	cancel      context.CancelFunc
	done        sync.WaitGroup
	mu          sync.Mutex
	err         error
	pods        map[types.UID]*v1.Pod
	convergence *convergence
	changed     chan struct{}
}

type stream struct {
	name  string
	list  func(context.Context, metav1.ListOptions) (runtime.Object, error)
	watch func(context.Context, metav1.ListOptions) (watch.Interface, error)
	file  *os.File
	rv    string
}

func events[T runtime.Object](name string, source interface {
	List(context.Context, metav1.ListOptions) (T, error)
	Watch(context.Context, metav1.ListOptions) (watch.Interface, error)
}) *stream {
	return &stream{name: name, watch: source.Watch, list: func(ctx context.Context, o metav1.ListOptions) (runtime.Object, error) { return source.List(ctx, o) }}
}

func startAPI(ctx context.Context, api kubernetes.Interface, dir string) (*apiRecorder, error) {
	live, cancel := context.WithCancel(context.WithoutCancel(ctx))
	r := &apiRecorder{dir: dir, cancel: cancel, pods: make(map[types.UID]*v1.Pod), changed: make(chan struct{}, 1)}
	core := api.CoreV1()
	for _, s := range []*stream{events("pods", core.Pods("default")), events("nodes", core.Nodes()), events("events", core.Events("default"))} {
		if err := r.subscribe(ctx, live, s); err != nil {
			return nil, errors.Join(err, r.close())
		}
	}
	return r, nil
}

func (r *apiRecorder) subscribe(ctx, live context.Context, s *stream) error {
	file, err := os.OpenFile(filepath.Join(r.dir, s.name+".jsonl"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	s.file = file
	if err := r.list(ctx, s); err != nil {
		return errors.Join(err, file.Close())
	}
	stop := context.AfterFunc(ctx, r.cancel)
	w, err := s.watch(live, metav1.ListOptions{ResourceVersion: s.rv, AllowWatchBookmarks: true})
	stop()
	if err != nil {
		return errors.Join(err, file.Close())
	}
	r.done.Go(func() {
		err := r.follow(live, s, w)
		if live.Err() != nil && errors.Is(err, context.Canceled) {
			err = nil
		}
		r.fail(errors.Join(err, file.Sync(), file.Close()))
	})
	return nil
}

func (r *apiRecorder) fail(err error) {
	if err == nil {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.err == nil {
		r.err = err
		r.notify()
	}
}

func (r *apiRecorder) list(ctx context.Context, s *stream) error {
	obj, err := s.list(ctx, metav1.ListOptions{})
	if err != nil {
		return err
	}
	metadata, err := meta.ListAccessor(obj)
	if err != nil {
		return err
	}
	s.rv = metadata.GetResourceVersion()
	return r.record(s, "LIST", obj)
}

func (r *apiRecorder) record(s *stream, kind string, obj runtime.Object) error {
	at := time.Now()
	line := struct {
		At              time.Time      `json:"at"`
		Type            string         `json:"type"`
		ResourceVersion string         `json:"resourceVersion"`
		Object          runtime.Object `json:"object,omitempty"`
	}{at.UTC(), kind, s.rv, obj}
	if err := json.NewEncoder(s.file).Encode(line); err != nil {
		return err
	}
	if s.name != "pods" {
		return nil
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	switch p := obj.(type) {
	case *v1.PodList:
		clear(r.pods)
		for i := range p.Items {
			r.pods[p.Items[i].UID] = &p.Items[i]
		}
	case *v1.Pod:
		if kind == "DELETED" {
			delete(r.pods, p.UID)
		} else {
			r.pods[p.UID] = p
		}
	default:
		return nil
	}
	if r.convergence != nil {
		r.convergence.observe(at, slices.Collect(maps.Values(r.pods)))
		r.notify()
	}
	return nil
}

func (r *apiRecorder) follow(ctx context.Context, s *stream, w watch.Interface) error {
	var err error
	for {
		if err == nil {
			err = r.receive(ctx, s, w)
			w.Stop()
		}
		if ctx.Err() != nil {
			return nil
		}
		if apierrors.IsResourceExpired(err) || apierrors.IsGone(err) {
			r.fail(fmt.Errorf("%s watch gap after %s", s.name, s.rv))
			if err := r.record(s, "GAP", nil); err != nil {
				return err
			}
			if err := r.list(ctx, s); err != nil {
				return err
			}
		} else if err != nil {
			return err
		}
		if err := engine.Wait(100 * time.Millisecond).Execute(ctx); err != nil {
			return nil
		}
		w, err = s.watch(ctx, metav1.ListOptions{ResourceVersion: s.rv, AllowWatchBookmarks: true})
	}
}

func (r *apiRecorder) receive(ctx context.Context, s *stream, w watch.Interface) error {
	for {
		select {
		case <-ctx.Done():
			return nil
		case event, ok := <-w.ResultChan():
			if !ok {
				return nil
			}
			if event.Type == watch.Error {
				return apierrors.FromObject(event.Object)
			}
			m, err := meta.Accessor(event.Object)
			if err != nil {
				return err
			}
			s.rv = m.GetResourceVersion()
			if event.Type != watch.Bookmark {
				if err := r.record(s, string(event.Type), event.Object); err != nil {
					return err
				}
			}
		}
	}
}

func (r *apiRecorder) notify() {
	select {
	case r.changed <- struct{}{}:
	default:
	}
}

func (r *apiRecorder) begin(nodes []string, old, next, uid string) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.convergence = newConvergence(nodes, old, next, uid)
	return r.err
}

func (r *apiRecorder) wait(ctx context.Context, applied time.Time, then, limit time.Duration) (string, error) {
	for {
		r.mu.Lock()
		end, reason := r.convergence.window(applied, then, limit)
		err := r.err
		r.mu.Unlock()
		if err != nil {
			return "", err
		}
		timer := time.NewTimer(time.Until(end))
		select {
		case <-ctx.Done():
			timer.Stop()
			return "", ctx.Err()
		case <-r.changed:
			timer.Stop()
		case <-timer.C:
			return reason, nil
		}
	}
}

func (r *apiRecorder) close() error {
	r.cancel()
	r.done.Wait()
	if r.convergence != nil {
		data, err := json.Marshal(r.convergence)
		if err != nil {
			return errors.Join(r.err, err)
		}
		return errors.Join(r.err, engine.WriteFile(filepath.Join(r.dir, "convergence.json"), data))
	}
	return r.err
}
