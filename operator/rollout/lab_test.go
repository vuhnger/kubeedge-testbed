package rollout

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	v1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/kubernetes/fake"
	"k8s.io/client-go/rest"
)

func TestSendPatch(t *testing.T) {
	var calls int
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Method != "PATCH" || r.Header.Get("Content-Type") != "application/strategic-merge-patch+json" {
			t.Error(r.Method, r.Header)
		}
		w.Header().Set("Retry-After", "1")
		w.WriteHeader(503)
	}))
	defer server.Close()
	api, err := kubernetes.NewForConfig(&rest.Config{Host: server.URL})
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	for range 2 {
		ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
		_, err := sendPatch(ctx, api, dir, "deployments", "web-uid", "image")
		cancel()
		if err == nil {
			t.Fatal("expected failure")
		}
	}
	if calls != 1 {
		t.Fatal(calls)
	}
	for _, name := range []string{"intent.json", "apply.json"} {
		if _, err := os.Stat(filepath.Join(dir, name)); err != nil {
			t.Fatal(err)
		}
	}
}

func TestLabClear(t *testing.T) {
	t.Run("foreign pods", func(t *testing.T) {
		api := fake.NewSimpleClientset(&v1.Service{ObjectMeta: meta.ObjectMeta{Name: "web", Namespace: "default", Labels: map[string]string{owner: "ours"}}}, &v1.Pod{ObjectMeta: meta.ObjectMeta{Name: "other", Namespace: "default", Labels: map[string]string{"app": "web"}}})
		lab := Lab{API: api, UID: "ours"}
		if err := lab.clear(t.Context()); err == nil {
			t.Fatal("accepted unrelated pod")
		}
		for _, a := range api.Actions() {
			if a.GetVerb() == "delete" {
				t.Fatal("partial deletion")
			}
		}
	})

}

func TestLabManifest(t *testing.T) {
	t.Run("untrusted manifest", func(t *testing.T) {
		api := fake.NewSimpleClientset(&v1.ConfigMap{ObjectMeta: meta.ObjectMeta{Name: "web-deployment", Namespace: "default"}, Data: map[string]string{"manifest.yaml": "kind: Pod"}})
		lab := Lab{API: api, ManifestDir: "../../manifests"}
		if _, err := lab.manifest(t.Context(), "web-deployment"); err == nil {
			t.Fatal("accepted changed manifest")
		}
	})
}
