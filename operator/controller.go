package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"time"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/rest"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/cache"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
	"sigs.k8s.io/controller-runtime/pkg/manager"
	"sigs.k8s.io/controller-runtime/pkg/metrics/server"
)

var campaignKind = schema.GroupVersionKind{Group: "testbed.vuhnger.github.io", Version: "v1alpha1", Kind: "Campaign"}

const finalizer = "testbed.vuhnger.github.io/collect"
const namespace = "default"

type labFactory func(folder, uid string, spec engine.Spec) engine.Lab

type operator struct {
	api    client.Client
	root   string
	newLab labFactory
	wake   chan struct{}
}

func serve(ctx context.Context, config *rest.Config, folder string, newLab labFactory) error {
	lock, err := engine.Lock(folder)
	if err != nil {
		return err
	}
	defer func() { _ = lock.Close() }()
	mgr, err := ctrl.NewManager(config, ctrl.Options{
		Metrics: server.Options{BindAddress: "0"},
		Cache:   cache.Options{DefaultNamespaces: map[string]cache.Config{namespace: {}}},
	})
	if err != nil {
		return err
	}
	api, err := client.New(config, client.Options{})
	if err != nil {
		return err
	}
	o := &operator{api: api, root: folder, newLab: newLab, wake: make(chan struct{}, 1)}
	campaign := &unstructured.Unstructured{}
	campaign.SetGroupVersionKind(campaignKind)
	if err := ctrl.NewControllerManagedBy(mgr).For(campaign).Complete(o); err != nil {
		return err
	}
	if err := mgr.Add(manager.RunnableFunc(o.work)); err != nil {
		return err
	}
	return mgr.Start(ctx)
}

func phase(obj *unstructured.Unstructured) string {
	value, _, _ := unstructured.NestedString(obj.Object, "status", "phase")
	return value
}

func (o *operator) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	obj := &unstructured.Unstructured{}
	obj.SetGroupVersionKind(campaignKind)
	if err := o.api.Get(ctx, req.NamespacedName, obj); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	switch phase(obj) {
	case "Done", "Blocked":
		if controllerutil.RemoveFinalizer(obj, finalizer) {
			return ctrl.Result{}, o.api.Update(ctx, obj)
		}
		return ctrl.Result{}, nil
	case "":
		if !obj.GetDeletionTimestamp().IsZero() {
			return ctrl.Result{}, nil
		}
		return ctrl.Result{}, o.queue(ctx, obj)
	case "Queued":
		if delay := time.Until(startTime(obj)); delay > 0 {
			return ctrl.Result{RequeueAfter: delay}, nil
		}
	}
	o.signal()
	return ctrl.Result{}, nil
}

func (o *operator) signal() {
	select {
	case o.wake <- struct{}{}:
	default:
	}
}

func (o *operator) queue(ctx context.Context, obj *unstructured.Unstructured) error {
	spec, err := parseSpec(obj)
	if err != nil {
		return err
	}
	if spec.Start.IsZero() {
		spec.Start = time.Now().UTC()
	}
	status := engine.Status{Phase: "Queued", Start: spec.Start, Seed: spec.Start.Unix(), Folder: o.folder(obj)}
	if err := o.writeStatus(ctx, obj, status); err != nil {
		return err
	}
	o.signal()
	return nil
}

func parseSpec(obj *unstructured.Unstructured) (engine.Spec, error) {
	var spec engine.Spec
	data, err := json.Marshal(obj.Object["spec"])
	if err != nil {
		return spec, err
	}
	err = json.Unmarshal(data, &spec)
	return spec, err
}

func startTime(obj *unstructured.Unstructured) time.Time {
	value, _, _ := unstructured.NestedString(obj.Object, "status", "start")
	start, _ := time.Parse(time.RFC3339Nano, value)
	return start
}

func (o *operator) folder(obj *unstructured.Unstructured) string {
	return filepath.Join(o.root, obj.GetName()+"-"+string(obj.GetUID()))
}

func (o *operator) work(ctx context.Context) error {
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-o.wake:
		case <-time.After(5 * time.Second):
		}
		for ctx.Err() == nil {
			obj, err := o.next(ctx)
			if err == nil && obj == nil {
				break
			}
			if err == nil {
				err = o.run(ctx, obj)
			}
			if err != nil {
				log.Print(err)
				if err := engine.Wait(5 * time.Second).Execute(ctx); err != nil {
					return nil
				}
			}
		}
	}
}

func (o *operator) next(ctx context.Context) (*unstructured.Unstructured, error) {
	list := &unstructured.UnstructuredList{}
	list.SetGroupVersionKind(campaignKind.GroupVersion().WithKind("CampaignList"))
	if err := o.api.List(ctx, list, client.InNamespace(namespace)); err != nil {
		return nil, err
	}
	var next *unstructured.Unstructured
	for i := range list.Items {
		obj := &list.Items[i]
		if controllerutil.ContainsFinalizer(obj, finalizer) {
			if phase(obj) == "Done" || phase(obj) == "Blocked" {
				continue
			}
			return obj, nil
		}
		if phase(obj) == "" && obj.GetDeletionTimestamp().IsZero() {
			if err := o.queue(ctx, obj); err != nil {
				return nil, err
			}
			continue
		}
		if phase(obj) != "Queued" || !obj.GetDeletionTimestamp().IsZero() || startTime(obj).After(time.Now()) {
			continue
		}
		spec, err := parseSpec(obj)
		if err == nil {
			err = spec.Validate()
		}
		if err != nil {
			start := startTime(obj)
			blocked := engine.Status{Phase: "Blocked", Start: start, Seed: start.Unix(), Cause: err.Error()}
			if err := o.writeStatus(ctx, obj, blocked); err != nil {
				return nil, err
			}
			continue
		}
		if next == nil || startTime(obj).Before(startTime(next)) {
			next = obj
		}
	}
	if next != nil {
		controllerutil.AddFinalizer(next, finalizer)
		if err := o.api.Update(ctx, next); err != nil {
			return nil, err
		}
	}
	return next, nil
}

func (o *operator) run(ctx context.Context, obj *unstructured.Unstructured) error {
	spec, err := parseSpec(obj)
	if err != nil {
		return err
	}
	spec.Start = startTime(obj)
	folder := o.folder(obj)
	updates := make(chan engine.Status, 1)
	reported := make(chan struct{})
	go func() {
		defer close(reported)
		for status := range updates {
			if err := o.writeStatus(ctx, obj, status); err != nil {
				log.Print(err)
			}
		}
	}()
	runner := engine.Runner{Folder: folder, Revision: os.Getenv("REVISION"), Image: os.Getenv("IMAGE"),
		Lab: o.newLab(folder, string(obj.GetUID()), spec),
		Report: func(s engine.Status) {
			if s.Phase != "Done" && s.Phase != "Blocked" {
				select {
				case <-updates:
				default:
				}
				updates <- s
			}
		},
	}
	if lab, ok := runner.Lab.(interface{ Stop() error }); ok {
		defer func() {
			if err := lab.Stop(); err != nil {
				log.Print(err)
			}
		}()
	}
	status, err := runner.Run(ctx, spec)
	close(updates)
	<-reported
	if ctx.Err() != nil || status.Phase == "" {
		return err
	}
	if err != nil && status.Cause == "" {
		status.Cause = err.Error()
	}
	return errors.Join(err, o.writeStatus(ctx, obj, status))
}

func (o *operator) writeStatus(ctx context.Context, obj *unstructured.Unstructured, status engine.Status) error {
	current := &unstructured.Unstructured{}
	current.SetGroupVersionKind(campaignKind)
	limited, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if err := o.api.Get(limited, client.ObjectKeyFromObject(obj), current); err != nil {
		return err
	}
	if current.GetUID() != obj.GetUID() {
		return fmt.Errorf("%s has a different UID", obj.GetName())
	}
	if status.Phase == "Queued" && phase(current) != "" {
		return nil
	}
	data, err := json.Marshal(status)
	if err != nil {
		return err
	}
	var fields map[string]any
	if err := json.Unmarshal(data, &fields); err != nil {
		return err
	}
	complete := "False"
	if status.Phase == "Done" {
		complete = "True"
	}
	transition := time.Now().UTC().Format(time.RFC3339Nano)
	old, _, _ := unstructured.NestedSlice(current.Object, "status", "conditions")
	if len(old) > 0 {
		condition := old[0].(map[string]any)
		if condition["status"] == complete {
			transition = condition["lastTransitionTime"].(string)
		}
	}
	fields["conditions"] = []any{map[string]any{"type": "Complete", "status": complete, "reason": status.Phase, "message": status.Cause, "lastTransitionTime": transition}}
	current.Object["status"] = fields
	return o.api.Status().Update(limited, current)
}
