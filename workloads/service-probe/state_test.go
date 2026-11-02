package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

const fakeProc = "testdata/proc"

func assertJSON(t *testing.T, value any, want string) {
	t.Helper()
	got, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != want {
		t.Fatalf("json differs\n got %s\nwant %s", got, want)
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

func TestSampleRecord(t *testing.T) {
	sample, err := takeSample(fakeProc, t.TempDir(), "node-1", time.Unix(0, 0))
	if err != nil {
		t.Fatal(err)
	}
	sample.Storage.TotalBytes, sample.Storage.FreeBytes = 1, 1
	page := os.Getpagesize()
	assertJSON(t, sample, fmt.Sprintf(`{"nodeName":"node-1","observedAt":"1970-01-01T00:00:00Z","cpuBusyJiffies":151,"cpuTotalJiffies":556,"memoryTotalBytes":4124995584,"memoryAvailableBytes":3584000000,`+
		`"storage":{"totalBytes":1,"freeBytes":1},"processes":[{"name":"edgecore","processCount":1,"memoryBytes":%d,"metric":"rss"},{"name":"edgemesh-agent","processCount":1,"memoryBytes":%d,"metric":"rss"},{"name":"everything smaller","processCount":1,"memoryBytes":%d,"metric":"rss"}],`+
		`"interfaces":[{"name":"lo","receivedBytes":1000,"receivedPackets":10,"receivedDrops":0,"sentBytes":1000,"sentPackets":10,"sentDrops":0},{"name":"eth0","receivedBytes":5000000,"receivedPackets":40000,"receivedDrops":7,"sentBytes":2500000,"sentPackets":20000,"sentDrops":3}]}`,
		179200*page, 10240*page, 8*page))
	if _, err := takeSample("testdata/absent", t.TempDir(), "n", time.Now()); err == nil {
		t.Fatal("a missing procfs must fail")
	}
}

func TestStateRecords(t *testing.T) {
	resolve := func(context.Context, string) ([]string, error) { return []string{"10.0.0.2", "10.0.0.1"}, nil }
	items := map[string]string{
		"dns":       `[{"address":"10.0.0.1"},{"address":"10.0.0.2"}]`,
		"endpoints": `[{"address":"10.244.2.5","pod":"echo-7c9d8b6f4-abcde","ready":true},{"address":"10.244.3.10","pod":"echo-7c9d8b6f4-klmno","ready":false},{"address":"10.244.3.9","pod":"echo-7c9d8b6f4-fghij","ready":true}]`,
		"mesh":      `[{"peer":"10.0.0.3","direction":"inbound","txQueueBytes":0,"rxQueueBytes":0,"retransmits":0},{"peer":"10.0.0.4","direction":"outbound","txQueueBytes":16,"rxQueueBytes":0,"retransmits":3},{"peer":"fd00::3","direction":"outbound","txQueueBytes":0,"rxQueueBytes":0,"retransmits":1}]`,
		"conntrack": `[{"original":{"source":"10.0.0.2","sourcePort":51000,"destination":"10.96.0.5","destinationPort":5003},"unreplied":false},{"original":{"source":"10.0.0.2","sourcePort":40000,"destination":"10.96.0.4","destinationPort":5001},"unreplied":true},{"original":{"source":"10.0.0.3","sourcePort":51001,"destination":"10.96.0.5","destinationPort":5002},"unreplied":false}]`,
	}
	for _, l := range stateLayers(resolve, serveFixture(t), fakeProc, 10) {
		record := l.record(context.Background(), "n")
		record.ObservedAt, record.MonotonicMillis = time.Time{}, 0
		assertJSON(t, record, fmt.Sprintf(`{"kind":"state","layer":%q,"nodeName":"n","observedAt":"0001-01-01T00:00:00Z","monotonicMillis":0,"error":"","items":%s}`, l.name, items[l.name]))
	}
}

func TestStateLayersReportTheirFailures(t *testing.T) {
	if _, err := stateLayers(nil, "", "testdata/absent", 2)[2].sample(context.Background()); err == nil {
		t.Fatal("a missing tcp table must fail")
	}
	got, err := stateLayers(nil, "", fakeProc, 2)[3].sample(context.Background())
	if len(got.([]conntrackEntry)) != 2 || err == nil || !strings.Contains(err.Error(), "more than 2 conntrack entries") {
		t.Fatalf("entries %+v err %v", got, err)
	}
}
