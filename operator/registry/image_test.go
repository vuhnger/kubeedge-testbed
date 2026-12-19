package registry_test

import (
	"net"
	"net/http/httptest"
	"testing"

	"github.com/google/go-containerregistry/pkg/name"
	served "github.com/google/go-containerregistry/pkg/registry"
	"github.com/google/go-containerregistry/pkg/v1/random"
	"github.com/google/go-containerregistry/pkg/v1/remote"
	"github.com/vuhnger/kubeedge-testbed/operator/registry"
)

func TestPin(t *testing.T) {
	server := httptest.NewServer(served.New())
	defer server.Close()
	_, port, err := net.SplitHostPort(server.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	index, err := random.Index(64, 2, 2)
	if err != nil {
		t.Fatal(err)
	}
	ref, err := name.NewTag("127.0.0.1:"+port+"/edgemesh-agent:v1.17.0", name.Insecure)
	if err != nil {
		t.Fatal(err)
	}
	if err := remote.WriteIndex(ref, index); err != nil {
		t.Fatal(err)
	}
	digest, err := index.Digest()
	if err != nil {
		t.Fatal(err)
	}

	pinned, err := registry.Pin(t.Context(), "registry.cloud:"+port+"/edgemesh-agent:v1.17.0")

	if want := "registry.cloud:" + port + "/edgemesh-agent@" + digest.String(); err != nil || pinned != want {
		t.Fatalf("Pin = %s, %v, want the index digest %s", pinned, err, want)
	}
}
