package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

const testProcRoot = "testdata/proc"

func metaServerServing(t *testing.T, handler http.HandlerFunc) *httptest.Server {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	return server
}

func metaServerWithFixture(t *testing.T) *httptest.Server {
	t.Helper()
	fixture, err := os.ReadFile(filepath.Join("testdata", "metaserver", "endpoints.json"))
	if err != nil {
		t.Fatal(err)
	}
	return metaServerServing(t, func(writer http.ResponseWriter, request *http.Request) {
		if request.URL.Path != "/api/v1/namespaces/testbed-system/endpoints/echo" {
			http.NotFound(writer, request)
			return
		}
		_, _ = writer.Write(fixture)
	})
}

func endpointsLayerFor(server *httptest.Server, service string, timeout time.Duration) EndpointsLayer {
	return EndpointsLayer{
		Client:    &http.Client{Timeout: timeout},
		BaseURL:   server.URL,
		Namespace: "testbed-system",
		Service:   service,
	}
}

func TestASlowMetaServerIsRecordedAsATimeoutNotAnEmptyView(t *testing.T) {
	slow := metaServerServing(t, func(_ http.ResponseWriter, request *http.Request) {
		<-request.Context().Done()
	})
	layer := endpointsLayerFor(slow, "echo", 30*time.Millisecond)

	sample := layer.Sample(context.Background())

	if got := ClassifyError(sample.Err); got != errorClassTimeout {
		t.Fatalf("error class %q would let a hung metaserver read as a service with no endpoints (%v)", got, sample.Err)
	}
	if len(sample.Items.([]EndpointAddress)) != 0 {
		t.Fatalf("a timed out sample must not carry addresses, got %+v", sample.Items)
	}
}

func TestAMissingTcpTableIsUnavailable(t *testing.T) {
	layer := MeshLayer{ProcRoot: t.TempDir(), TunnelPort: 20006}

	sample := layer.Sample(context.Background())

	if got := ClassifyError(sample.Err); got != errorClassUnavailable {
		t.Fatalf("error class %q would let an unmounted procfs read as a node with no tunnels", got)
	}
}

func TestConntrackStopsAtTheCapAndSaysSo(t *testing.T) {
	layer := ConntrackLayer{ProcRoot: testProcRoot, ServicePorts: []int{5001, 5002, 5003}, MaxEntries: 2}

	sample := layer.Sample(context.Background())

	if !sample.Truncated || len(sample.Items.([]ConntrackEntry)) != 2 {
		t.Fatalf("a capped sample must hold the cap and be flagged, got truncated=%v with %+v", sample.Truncated, sample.Items)
	}
}

func TestALayerErrorIsRecordedAndTheTickerKeepsGoing(t *testing.T) {
	recorder := &memoryRecorder{}
	schedules := []LayerSchedule{{
		Layer:    ConntrackLayer{ProcRoot: t.TempDir(), ServicePorts: []int{5003}, MaxEntries: 10},
		Interval: 5 * time.Millisecond,
		Deadline: time.Second,
	}}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Millisecond)
	defer cancel()

	RunState(ctx, schedules, StateSettings{
		NodeName:    "exp-edge-1",
		Environment: "exp",
		Service:     ServiceView{Namespace: "testbed-system", Name: "echo", Port: 5003},
		Clock:       SystemClock(),
		Logger:      quietLogger(),
	}, recorder)

	recorder.guard.Lock()
	defer recorder.guard.Unlock()
	if len(recorder.records) < 2 {
		t.Fatalf("a failing layer must keep sampling, got %d records", len(recorder.records))
	}
	if record := recorder.records[0].(StateRecord); record.ErrorClass != errorClassUnavailable || record.Layer != layerConntrack {
		t.Fatalf("record %+v does not carry the failure", record)
	}
}
