package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

const (
	fakeProc    = "testdata/proc"
	metricsKeys = ".nodeName .observedAt .cpuBusyJiffies .cpuTotalJiffies .memoryTotalBytes .memoryAvailableBytes .storage .storage.path .storage.totalBytes .storage.freeBytes .processes .processes[].name .processes[].processCount .processes[].memoryBytes .processes[].metric .interfaces .interfaces[].name .interfaces[].receivedBytes .interfaces[].receivedPackets .interfaces[].receivedDrops .interfaces[].sentBytes .interfaces[].sentPackets .interfaces[].sentDrops"
	stateHead   = ".kind .layer .nodeName .observedAt .monotonicMillis .latencyMillis .errorClass .error .service .service.namespace .service.name .service.port .version .items"
)

func keyPaths(t *testing.T, value any) []string {
	t.Helper()
	data, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	var paths []string
	var walk func(path string)
	walk = func(path string) {
		token, err := decoder.Token()
		if err != nil {
			t.Fatal(err)
		}
		switch token {
		case json.Delim('{'):
			for decoder.More() {
				key, _ := decoder.Token()
				child := path + "." + key.(string)
				if !slices.Contains(paths, child) {
					paths = append(paths, child)
				}
				walk(child)
			}
			_, _ = decoder.Token()
		case json.Delim('['):
			for decoder.More() {
				walk(path + "[]")
			}
			_, _ = decoder.Token()
		}
	}
	walk("")
	return paths
}

func assertKeys(t *testing.T, value any, want string) {
	t.Helper()
	if got := keyPaths(t, value); !slices.Equal(got, strings.Fields(want)) {
		t.Fatalf("keys differ\n got %v\nwant %v", got, strings.Fields(want))
	}
}

func fakeAPI(t *testing.T, handler http.HandlerFunc) string {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	return server.URL
}

func serveFixture(t *testing.T) string {
	t.Helper()
	fixture, err := os.ReadFile("testdata/metaserver/endpoints.json")
	if err != nil {
		t.Fatal(err)
	}
	return fakeAPI(t, func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(fixture) })
}

func TestSampleValues(t *testing.T) {
	sample, err := takeSample(fakeProc, t.TempDir(), "node-1", time.Unix(0, 0))
	if err != nil {
		t.Fatal(err)
	}
	if sample.CPUTotalJiffies != 556 || sample.CPUBusyJiffies != 151 {
		t.Fatalf("jiffies busy %d total %d", sample.CPUBusyJiffies, sample.CPUTotalJiffies)
	}
	if sample.MemoryTotalBytes != 4028316*1024 || sample.MemoryAvailableBytes != 3500000*1024 {
		t.Fatalf("memory %d %d", sample.MemoryTotalBytes, sample.MemoryAvailableBytes)
	}
	if want := (iface{"eth0", 5000000, 40000, 7, 2500000, 20000, 3}); sample.Interfaces[1] != want {
		t.Fatalf("interface %+v, want %+v", sample.Interfaces[1], want)
	}
	want := []processMemory{{"edgecore", 1, 716800 * 1024, "pss"}, {"edgemesh-agent", 1, 40960 * 1024, "pss"}, {"everything smaller", 1, 8 * uint64(os.Getpagesize()), "rss"}}
	if !slices.Equal(sample.Processes, want) {
		t.Fatalf("processes %+v, want %+v", sample.Processes, want)
	}
	assertKeys(t, sample, metricsKeys)
}

func TestSampleErrors(t *testing.T) {
	for name, root := range map[string]string{"missing procfs": "testdata/absent", "no MemAvailable": "testdata/nomemavailable"} {
		if _, err := takeSample(root, t.TempDir(), "n", time.Now()); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
	if _, err := takeSample(fakeProc, "testdata/absent-storage", "n", time.Now()); err == nil {
		t.Error("missing storage: expected an error")
	}
}

func TestMeshPeers(t *testing.T) {
	result := meshLayer(fakeProc)
	want := []meshPeer{{"10.0.0.3", 45000, "inbound", 0, 0, 0}, {"10.0.0.4", 20006, "outbound", 16, 0, 3}, {"fd00::3", 20006, "outbound", 0, 0, 1}}
	if result.err != nil || !slices.Equal(result.items.([]meshPeer), want) {
		t.Fatalf("peers %+v err %v, want %+v", result.items, result.err, want)
	}
	if got := classifyError(meshLayer("testdata/absent").err); got != "unavailable" {
		t.Fatalf("missing tcp table classified %q", got)
	}
}

func TestConntrack(t *testing.T) {
	result := conntrackLayer(fakeProc, 10)
	got := result.items.([]conntrackEntry)
	if result.err != nil || len(got) != 3 || result.truncated {
		t.Fatalf("entries %+v err %v truncated %v", got, result.err, result.truncated)
	}
	if first := got[0]; first.TimeoutSeconds != 431999 || !first.Assured || first.State != "ESTABLISHED" || first.Reply.Source != "10.244.1.7" {
		t.Fatalf("established entry %+v", first)
	}
	if udp := got[1]; !udp.Unreplied || udp.State != "" || udp.Protocol != "udp" {
		t.Fatalf("udp entry %+v", udp)
	}
	if capped := conntrackLayer(fakeProc, 2); len(capped.items.([]conntrackEntry)) != 2 || !capped.truncated {
		t.Fatalf("cap not applied: %+v", capped)
	}
}

func TestEndpoints(t *testing.T) {
	result := endpointsLayer(context.Background(), serveFixture(t))
	want := []endpoint{{"10.244.2.5", "echo-7c9d8b6f4-abcde", "exp-edge-2", true}, {"10.244.3.10", "echo-7c9d8b6f4-klmno", "exp-edge-3", false}, {"10.244.3.9", "echo-7c9d8b6f4-fghij", "exp-edge-3", true}}
	if result.err != nil || result.version != "41872" || !slices.Equal(result.items.([]endpoint), want) {
		t.Fatalf("endpoints %+v", result)
	}
}

func TestSlowEndpointsTimeOut(t *testing.T) {
	url := fakeAPI(t, func(_ http.ResponseWriter, r *http.Request) { <-r.Context().Done() })
	slow := layer{"endpoints", 50 * time.Millisecond, func(ctx context.Context) layerResult { return endpointsLayer(ctx, url) }}
	record := sampleLayer(context.Background(), "n", slow)
	data, _ := json.Marshal(record)
	if record.ErrorClass != "timeout" || !strings.Contains(string(data), `"items":[]`) {
		t.Fatalf("record %s", data)
	}
}

func TestStateKeys(t *testing.T) {
	url := serveFixture(t)
	resolve := func(context.Context, string) ([]string, error) { return []string{"10.0.0.1"}, nil }
	layers := map[string]struct {
		sample func(context.Context) layerResult
		keys   string
	}{
		"dns":       {func(ctx context.Context) layerResult { return dnsLayer(ctx, resolve, "echo.test") }, ".items[].address"},
		"endpoints": {func(ctx context.Context) layerResult { return endpointsLayer(ctx, url) }, ".items[].address .items[].pod .items[].endpointNode .items[].ready"},
		"mesh":      {func(context.Context) layerResult { return meshLayer(fakeProc) }, ".items[].peer .items[].peerPort .items[].direction .items[].txQueueBytes .items[].rxQueueBytes .items[].retransmits"},
		"conntrack": {func(context.Context) layerResult { return conntrackLayer(fakeProc, 10) }, ".items[].protocol .items[].state .items[].timeoutSeconds .items[].original .items[].original.source .items[].original.sourcePort .items[].original.destination .items[].original.destinationPort .items[].reply .items[].reply.source .items[].reply.sourcePort .items[].reply.destination .items[].reply.destinationPort .items[].unreplied .items[].assured"},
	}
	for name, l := range layers {
		record := sampleLayer(context.Background(), "n", layer{name, time.Second, l.sample})
		assertKeys(t, record, stateHead+" "+l.keys+" .truncated")
	}
}
