package rollout

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	v1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/wait"
	"k8s.io/utils/ptr"
)

const namespace = "default"
const owner = "testbed.vuhnger.github.io/campaign"
const clientLabel = "testbed-client"

type removal func(context.Context) error

func owned[T meta.Object](ctx context.Context, uid string, resource interface {
	Get(context.Context, string, meta.GetOptions) (T, error)
	Delete(context.Context, string, meta.DeleteOptions) error
}) (removal, error) {
	current, err := resource.Get(ctx, "web", meta.GetOptions{})
	if apierrors.IsNotFound(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if current.GetLabels()[owner] != uid {
		return nil, errors.New("web belongs to another owner")
	}
	return func(ctx context.Context) error {
		return ignoreMissing(resource.Delete(ctx, "web", deleteOptions(current)))
	}, nil
}

func deleteOptions(obj meta.Object) meta.DeleteOptions {
	return meta.DeleteOptions{Preconditions: &meta.Preconditions{UID: ptr.To(obj.GetUID())}, PropagationPolicy: ptr.To(meta.DeletePropagationForeground)}
}

func ignoreMissing(err error) error {
	if apierrors.IsNotFound(err) {
		return nil
	}
	return err
}

func (l *Lab) pods(ctx context.Context, selector string) ([]v1.Pod, error) {
	list, err := l.API.CoreV1().Pods(namespace).List(ctx, meta.ListOptions{LabelSelector: selector})
	if err != nil {
		return nil, err
	}
	for i := range list.Items {
		p := &list.Items[i]
		if p.Labels[owner] != l.UID {
			return nil, fmt.Errorf("refusing foreign pod %s", p.Name)
		}
	}
	return list.Items, nil
}

func (l *Lab) stopClients(ctx context.Context) error {
	pods, err := l.pods(ctx, "app="+clientLabel)
	if err != nil {
		return err
	}
	var failures []error
	for i := range pods {
		p := &pods[i]
		if p.DeletionTimestamp == nil {
			failures = append(failures, ignoreMissing(l.API.CoreV1().Pods(namespace).Delete(ctx, p.Name, deleteOptions(p))))
		}
	}
	if err := errors.Join(failures...); err != nil {
		return err
	}
	return wait.PollUntilContextCancel(ctx, time.Second, true, func(ctx context.Context) (bool, error) {
		clients, err := l.pods(ctx, "app="+clientLabel)
		return len(clients) == 0, err
	})
}

func (l *Lab) inspect(ctx context.Context) ([]removal, error) {
	d, err := owned(ctx, l.UID, l.API.AppsV1().Deployments(namespace))
	if err != nil {
		return nil, err
	}
	ds, err := owned(ctx, l.UID, l.API.AppsV1().DaemonSets(namespace))
	if err != nil {
		return nil, err
	}
	svc, err := owned(ctx, l.UID, l.API.CoreV1().Services(namespace))
	if err != nil {
		return nil, err
	}
	var actions []removal
	for _, remove := range []removal{d, ds, svc} {
		if remove != nil {
			actions = append(actions, remove)
		}
	}
	return actions, nil
}

func (l *Lab) clear(ctx context.Context) error {
	actions, err := l.inspect(ctx)
	if err != nil {
		return err
	}
	if _, err := l.pods(ctx, "app=web"); err != nil {
		return err
	}
	if err := l.stopClients(ctx); err != nil {
		return err
	}
	for _, remove := range actions {
		if err := remove(ctx); err != nil {
			return err
		}
	}
	return wait.PollUntilContextCancel(ctx, time.Second, true, func(ctx context.Context) (bool, error) {
		actions, err := l.inspect(ctx)
		if err != nil || len(actions) > 0 {
			return false, err
		}
		pods, err := l.pods(ctx, "app=web")
		return len(pods) == 0, err
	})
}

func (l *Lab) Reset(ctx context.Context, a engine.Attempt) error {
	if !l.rollout() {
		return l.Lab.Reset(ctx, a)
	}
	if err := l.freeze(ctx); err != nil {
		return err
	}
	if err := l.clear(ctx); err != nil {
		return err
	}
	if err := l.switchMesh(ctx, a); err != nil {
		return err
	}
	if err := l.Lab.Reset(ctx, a); err != nil {
		return err
	}
	return l.Prepare(ctx, a, l.Images)
}
