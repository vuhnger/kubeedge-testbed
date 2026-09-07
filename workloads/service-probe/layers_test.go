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

func TestTheEndpointsViewListsReadyAndNotReadyAddressesSorted(t *testing.T) {
	layer := endpointsLayerFor(metaServerWithFixture(t), "echo", time.Second)

	sample := layer.Sample(context.Background())
	if sample.Err != nil {
		t.Fatalf("the fixture must parse: %v", sample.Err)
	}

	addresses := sample.Items.([]EndpointAddress)
	if len(addresses) != 3 {
		t.Fatalf("got %d addresses, want 3; a dropped not-ready address would hide a backend that is about to serve", len(addresses))
	}
	if addresses[0].Address != "10.244.2.5" || !addresses[0].Ready || addresses[0].Pod != "echo-7c9d8b6f4-abcde" {
		t.Fatalf("first address %+v is not the lowest ready one", addresses[0])
	}
	if addresses[2].Address != "10.244.3.9" || addresses[1].Ready {
		t.Fatalf("addresses %+v are not sorted with the not-ready one flagged", addresses)
	}
	if sample.Version != "41872" {
		t.Fatalf("version %q would not let the analysis tell two views apart", sample.Version)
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

func TestAMissingEndpointsObjectIsNotFoundNotEmpty(t *testing.T) {
	layer := endpointsLayerFor(metaServerWithFixture(t), "nobody", time.Second)

	sample := layer.Sample(context.Background())

	if got := ClassifyError(sample.Err); got != errorClassNotFound {
		t.Fatalf("error class %q would make a deleted service look like one with zero ready backends", got)
	}
}

func TestOnlyTunnelSocketsAreKept(t *testing.T) {
	layer := MeshLayer{ProcRoot: testProcRoot, TunnelPort: 20006}

	sample := layer.Sample(context.Background())
	if sample.Err != nil {
		t.Fatalf("the fixture must parse: %v", sample.Err)
	}

	peers := sample.Items.([]MeshPeer)
	if len(peers) != 3 {
		t.Fatalf("got %d peers, want 3; ssh sessions, listeners and closing sockets must not count as tunnel peers: %+v", len(peers), peers)
	}
	if peers[0].Peer != "10.0.0.3" || peers[0].PeerPort != 45000 || peers[0].Direction != directionInbound {
		t.Fatalf("first peer %+v should be the inbound connection from 10.0.0.3:45000", peers[0])
	}
	if peers[1].Peer != "10.0.0.4" || peers[1].Direction != directionOutbound || peers[1].Retransmits != 3 || peers[1].TxQueueBytes != 16 {
		t.Fatalf("second peer %+v should be outbound to 10.0.0.4 with 3 retransmits and 16 queued bytes", peers[1])
	}
	if peers[2].Peer != "fd00::3" || peers[2].Retransmits != 1 {
		t.Fatalf("third peer %+v should be the ipv6 tunnel to fd00::3", peers[2])
	}
}

func TestAMissingTcpTableIsUnavailable(t *testing.T) {
	layer := MeshLayer{ProcRoot: t.TempDir(), TunnelPort: 20006}

	sample := layer.Sample(context.Background())

	if got := ClassifyError(sample.Err); got != errorClassUnavailable {
		t.Fatalf("error class %q would let an unmounted procfs read as a node with no tunnels", got)
	}
}

func TestConntrackEntriesAreFilteredByServicePort(t *testing.T) {
	layer := ConntrackLayer{ProcRoot: testProcRoot, ServicePorts: []int{5001, 5002, 5003}, MaxEntries: 10000}

	sample := layer.Sample(context.Background())
	if sample.Err != nil {
		t.Fatalf("the fixture must parse: %v", sample.Err)
	}

	entries := sample.Items.([]ConntrackEntry)
	if len(entries) != 3 {
		t.Fatalf("got %d entries, want 3; ssh and dns flows must not be counted as service flows: %+v", len(entries), entries)
	}
	if entries[0].Protocol != "tcp" || entries[0].State != "ESTABLISHED" || !entries[0].Assured || entries[0].Unreplied {
		t.Fatalf("first entry %+v should be the assured established tcp flow", entries[0])
	}
	if entries[0].Reply.Source != "10.244.1.7" || entries[0].Reply.SourcePort != 5003 {
		t.Fatalf("reply tuple %+v should point at the backend pod", entries[0].Reply)
	}
	if entries[1].Protocol != "udp" || !entries[1].Unreplied || entries[1].State != "" {
		t.Fatalf("second entry %+v should be the unreplied udp flow with no state", entries[1])
	}
	if sample.Truncated {
		t.Fatal("three entries under a cap of ten thousand must not be marked truncated")
	}
}

func TestConntrackIsUnavailableNotEmptyWhenTheFileIsMissing(t *testing.T) {
	layer := ConntrackLayer{ProcRoot: t.TempDir(), ServicePorts: []int{5003}, MaxEntries: 10}

	sample := layer.Sample(context.Background())

	if got := ClassifyError(sample.Err); got != errorClassUnavailable {
		t.Fatalf("error class %q would let a node without nf_conntrack read as one with no flows", got)
	}
	if len(sample.Items.([]ConntrackEntry)) != 0 {
		t.Fatalf("an unavailable sample must carry no entries, got %+v", sample.Items)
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
