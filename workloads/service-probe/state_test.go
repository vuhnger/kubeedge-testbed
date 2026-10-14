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
		token, _ := decoder.Token()
		if _, isContainer := token.(json.Delim); !isContainer {
			return
		}
		for decoder.More() {
			child := path + "[]"
			if token == json.Delim('{') {
				key, _ := decoder.Token()
				if child = path + "." + key.(string); !slices.Contains(paths, child) {
					paths = append(paths, child)
				}
			}
			walk(child)
		}
		_, _ = decoder.Token()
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

func serveFixture(t *testing.T) string {
	t.Helper()
	fixture, err := os.ReadFile("testdata/metaserver/endpoints.json")
	if err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(fixture) }))
	t.Cleanup(server.Close)
	return server.URL
}

func TestSampleValues(t *testing.T) {
	sample, err := takeSample(fakeProc, t.TempDir(), "node-1", time.Unix(0, 0))
	if err != nil {
		t.Fatal(err)
	}
	want := []processMemory{{"edgecore", 1, 716800 * 1024, "pss"}, {"edgemesh-agent", 1, 40960 * 1024, "pss"}, {"everything smaller", 1, 8 * uint64(os.Getpagesize()), "rss"}}
	if sample.CPUTotalJiffies != 556 || sample.CPUBusyJiffies != 151 || sample.MemoryTotalBytes != 4028316*1024 || sample.MemoryAvailableBytes != 3500000*1024 ||
		sample.Interfaces[1] != (iface{"eth0", 5000000, 40000, 7, 2500000, 20000, 3}) || !slices.Equal(sample.Processes, want) {
		t.Fatalf("sample %+v", sample)
	}
	assertKeys(t, sample, metricsKeys)
	if _, err := takeSample("testdata/absent", t.TempDir(), "n", time.Now()); err == nil {
		t.Fatal("a missing procfs must fail")
	}
}

func TestMeshPeers(t *testing.T) {
	result := meshLayer(fakeProc)
	want := []meshPeer{{"10.0.0.3", 45000, "inbound", 0, 0, 0}, {"10.0.0.4", 20006, "outbound", 16, 0, 3}, {"fd00::3", 20006, "outbound", 0, 0, 1}}
	if result.err != nil || !slices.Equal(result.items.([]meshPeer), want) {
		t.Fatalf("peers %+v err %v, want %+v", result.items, result.err, want)
	}
	if meshLayer("testdata/absent").err == nil {
		t.Fatal("a missing tcp table must fail")
	}
}

func TestConntrack(t *testing.T) {
	result := conntrackLayer(fakeProc, 10)
	got := result.items.([]conntrackEntry)
	if result.err != nil || len(got) != 3 || result.truncated || got[0].TimeoutSeconds != 431999 || !got[0].Assured || got[0].State != "ESTABLISHED" ||
		got[0].Reply.Source != "10.244.1.7" || !got[1].Unreplied || got[1].State != "" || got[1].Protocol != "udp" {
		t.Fatalf("entries %+v err %v", got, result.err)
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
