package main

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"
)

func assertKeys(t *testing.T, record map[string]any, want string) {
	t.Helper()
	found := map[string]bool{}
	keyPaths(record, "", found)
	got := make([]string, 0, len(found))
	for path := range found {
		got = append(got, path)
	}
	slices.Sort(got)
	expected := strings.Fields(want)
	slices.Sort(expected)
	if !slices.Equal(got, expected) {
		t.Fatalf("the ingest reads these keys from the spool, so a changed set breaks it.\ngot  %v\nwant %v", got, expected)
	}
}

func TestAProbeRecordKeepsTheKeysTheIngestReads(t *testing.T) {
	identity := Identity{PodName: "echo-abc", PodIP: "10.244.2.5", NodeName: "exp-edge-2"}
	prober := loopbackProber(t, loopbackEchoServer(t, identity))
	record := prober.Attempt(context.Background(), 7)
	if record.Outcome != outcomeSuccess || record.Response.Responder != identity {
		t.Fatalf("a served attempt must be a success naming the responder, got %+v", record)
	}
	if record.TotalLatencyMillis <= 0 || record.Sequence != 7 || record.RunID != "run-1" {
		t.Fatalf("record %+v does not describe the attempt that was sent", record)
	}

	spool, path := openTestSpool(t)
	if err := spool.Append(record); err != nil {
		t.Fatal(err)
	}

	assertKeys(t, readSpool(t, path)[0], `.kind .runId .nodeName .sequence .sentAt .monotonicMillis .transport
		.target.name .target.port .target.dnsServer
		.dns.addresses[] .dns.latencyMillis .dns.errorClass .dns.error
		.connect.address .connect.latencyMillis .connect.errorClass .connect.error
		.response.latencyMillis .response.errorClass .response.error
		.response.responder.podName .response.responder.podIP .response.responder.nodeName
		.totalLatencyMillis .outcome .failedPhase .errorClass`)
}

func TestEveryStateLayerKeepsTheKeysTheIngestReads(t *testing.T) {
	const common = `.kind .layer .nodeName .environment .observedAt .monotonicMillis .latencyMillis .errorClass .error
		.service.namespace .service.name .service.port .version .truncated`
	layers := []struct {
		layer Layer
		items string
	}{
		{DNSLayer{Resolve: resolveTo("10.96.0.5"), Host: "echo.testbed-system.svc.cluster.local"}, ".items[].address"},
		{endpointsLayerFor(metaServerWithFixture(t), "echo", time.Second), ".items[].address .items[].pod .items[].endpointNode .items[].ready"},
		{MeshLayer{ProcRoot: testProcRoot, TunnelPort: 20006}, ".items[].peer .items[].peerPort .items[].direction .items[].txQueueBytes .items[].rxQueueBytes .items[].retransmits"},
		{
			ConntrackLayer{ProcRoot: testProcRoot, ServicePorts: []int{5001, 5002, 5003}, MaxEntries: 100},
			`.items[].protocol .items[].state .items[].timeoutSeconds .items[].unreplied .items[].assured
			.items[].original.source .items[].original.sourcePort .items[].original.destination .items[].original.destinationPort
			.items[].reply.source .items[].reply.sourcePort .items[].reply.destination .items[].reply.destinationPort`,
		},
	}
	settings := StateSettings{
		NodeName:    "exp-edge-1",
		Environment: "exp",
		Service:     ServiceView{Namespace: "testbed-system", Name: "echo", Port: 5003},
	}

	for _, entry := range layers {
		t.Run(entry.layer.Name(), func(t *testing.T) {
			record := SampleLayer(context.Background(), LayerSchedule{Layer: entry.layer, Deadline: time.Second}, settings)
			if record.ErrorClass != "" {
				t.Fatalf("the layer failed: %s", record.Error)
			}
			spool, path := openTestSpool(t)
			if err := spool.Append(record); err != nil {
				t.Fatal(err)
			}
			assertKeys(t, readSpool(t, path)[0], common+" "+entry.items)
		})
	}
}

func TestMeshKeepsTunnelSocketsFromBothTables(t *testing.T) {
	sample := MeshLayer{ProcRoot: testProcRoot, TunnelPort: 20006}.Sample(context.Background())
	if sample.Err != nil {
		t.Fatal(sample.Err)
	}
	want := []MeshPeer{
		{Peer: "10.0.0.3", PeerPort: 45000, Direction: directionInbound},
		{Peer: "10.0.0.4", PeerPort: 20006, Direction: directionOutbound, TxQueueBytes: 16, Retransmits: 3},
		{Peer: "fd00::3", PeerPort: 20006, Direction: directionOutbound, Retransmits: 1},
	}
	if got := sample.Items.([]MeshPeer); !slices.Equal(got, want) {
		t.Fatalf("got %+v, want %+v", got, want)
	}
}

func TestConntrackKeepsEntriesForTheWatchedPorts(t *testing.T) {
	sample := ConntrackLayer{ProcRoot: testProcRoot, ServicePorts: []int{5001, 5002, 5003}, MaxEntries: 100}.Sample(context.Background())
	if sample.Err != nil {
		t.Fatal(sample.Err)
	}
	var established, unreplied *ConntrackEntry
	entries := sample.Items.([]ConntrackEntry)
	for index := range entries {
		switch {
		case established == nil && entries[index].Protocol == "tcp" && entries[index].State == "ESTABLISHED":
			established = &entries[index]
		case entries[index].Protocol == "udp" && entries[index].Unreplied:
			unreplied = &entries[index]
		}
	}
	if established == nil || established.TimeoutSeconds != 431999 || !established.Assured {
		t.Fatalf("the established tcp entry is missing or misparsed in %+v", entries)
	}
	if unreplied == nil || unreplied.State != "" {
		t.Fatalf("the unreplied udp entry is missing or misparsed in %+v", entries)
	}
}
