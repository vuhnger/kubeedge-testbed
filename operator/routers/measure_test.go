package routers

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestLab_Close(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "uid-1")
	if err := os.MkdirAll(filepath.Join(root, "journal"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	rows := []string{}
	for seq, version := range []string{"v1", "v2", "v1", "v2", "v1"} {
		rows = append(rows, fmt.Sprintf(`{"client":"a","node":"a","seq":%d,"sent":"2026-12-14T12:00:0%dZ","mono_ms":%d,"outcome":"answer","version":"%s","lag_ms":0,"latency_ms":1}`, seq, seq, seq*1000, version))
	}
	rows[2] = strings.Replace(rows[2], `"latency_ms":1`, `"latency_ms":1250`, 1)
	rows = append(rows, `{"client":"a","final":true,"slots":5,"completed":5,"missed":0,"dropped":0}`)
	for name, data := range map[string]string{
		"client-a.jsonl": strings.Join(rows, "\n"), "client-a.jsonl.verified": "",
		"client-unverified.jsonl": "bad", "api.verified": "",
		"pods.jsonl":  `{"at":"2026-12-14T12:00:01.500Z","type":"LIST","resourceVersion":"12","object":{"items":[]}}`,
		"nodes.jsonl": "", "events.jsonl": "",
		"steady.json":              `"2026-12-14T12:00:00Z"`,
		"apply.json":               `{"apply_sent":"2026-12-14T12:00:00.990Z","t_apply":"2026-12-14T12:00:01Z"}`,
		"convergence.json":         `{"first":{"a":"2026-12-14T12:00:03.250Z"},"final":{"a":true}}`,
		"clock-before.json":        `{"Hosts":{"cloud":{"BoundMS":2.5,"Boot":"abc"}}}`,
		"clock-after.json":         `{"Hosts":{"cloud":{"BoundMS":2.5,"Boot":"abc"}},"WindowBoundMS":{"cloud":2,"a":3},"MaxWindowCombinedMS":5}`,
		"../journal/00000001.json": `{"attempt":1,"variant":"d","phase":"Resting","Position":1,"end":"2026-12-14T12:00:03.500Z","stopReason":"converged"}`,
		"edgemesh-a.log": strings.Join([]string{
			`2026-12-14T12:00:01.100000001Z stderr F I1214 12:00:01.100000       1 loadbalancer.go:663] "LoadBalancerEX: Setting endpoints for service" servicePortName="default/web:http-web" endpoints=[edge-1:web-b:10.244.1.5:8080 edge-2:web-c:10.244.2.5:8080]`,
			`2026-12-14T12:00:01.2Z stderr F I1214 12:00:01.200000       1 tunnel.go:333] Proxy service got a new stream from {12D3: [/ip4/10.10.0.12/tcp/20006]}`,
			`2026-12-14T12:00:01.3Z stderr F I1214 12:00:01.300000       1 loadbalancer.go:966] Dial libp2p network between web-c - {tcp edge-2 10.244.2.5:8080}`,
			`2026-12-14T12:00:01.35Z stderr F E1214 12:00:01.350000       1 loadbalancer.go:920] "Dial failed" err="get proxy stream from edge-1 error: Proxy.type is FAILED" endpoint:="edge-1:web-69684cc769-x258p:10.244.1.243:8080"`,
			`2026-12-14T12:00:01.4Z stderr F I1214 12:00:01.400000       1 loadbalancer.go:954] Dial legacy network between web-b - {tcp edge-1 10.244.1.5:8080}`,
			`2026-12-14T12:00:01.6Z stderr F E1214 12:00:01.600000       1 loadbalancer.go:910] "Couldn't find an endpoint for service" err="missing endpoints" service="default/web:http-web"`,
			`2026-12-14T12:00:06.5Z stderr F E1214 12:00:06.500000       1 loadbalancer.go:920] "Dial failed" err="get proxy stream from edge-3 error: libp2p dial failed" endpoint:="edge-3:web-d:10.244.3.5:8080"`,
			`2026-12-14T12:00:07Z stderr F I1214 12:00:07.000000       1 loadbalancer.go:954] Dial legacy network between web-b - {tcp edge-1 10.244.1.5:8080}`,
		}, "\n"),
		"edgemesh-a.log.verified": "",
	} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(data+"\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	lab := NewLab(root, "uid", []string{"api", "clients"}, nil)
	for range 2 {
		if err := load(t.Context(), lab.folder, "uid-1"); err != nil {
			t.Fatal(err)
		}
		if err := lab.Close(t.Context()); err != nil {
			t.Fatal(err)
		}
	}
	query := `SELECT (FROM requests SELECT count(*)), (FROM api SELECT count(*)),(FROM clocks SELECT count(*)),(FROM counts SELECT sum(completed)),delay_ms,overlapping_reply, t_v2_after_reply IS NULL, clock_bound_ms, switch_order FROM switches;`
	data, err := exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), query).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "5,1,2,5,-250.0,true,true,5.0,before" {
		t.Fatal(string(data), err)
	}
	mesh := `SELECT string_agg(concat_ws('|', strftime(logged, '%S.%f'), event, pod, target, service, endpoints, error), chr(10) ORDER BY line) FROM mesh WHERE node = 'a' AND event IS NOT NULL;`
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-list", filepath.Join(root, "campaign.duckdb"), mesh).CombinedOutput()
	want := strings.Join([]string{
		"01.100000|endpoints|default/web:http-web|[edge-1:web-b:10.244.1.5:8080 edge-2:web-c:10.244.2.5:8080]",
		"01.300000|tunnel|web-c|edge-2",
		"01.350000|failed|web-69684cc769-x258p|edge-1|get proxy stream from edge-1 error: Proxy.type is FAILED",
		"01.400000|local|web-b|edge-1",
		"01.600000|missing|default/web:http-web|missing endpoints",
		"06.500000|failed|web-d|edge-3|get proxy stream from edge-3 error: libp2p dial failed",
		"07.000000|local|web-b|edge-1",
	}, "\n")
	if err != nil || strings.TrimSpace(string(data)) != want {
		t.Fatalf("mesh view:\n%s\nwant:\n%s\n%v", data, want, err)
	}
	stalls := `UPDATE attempts SET t_end = '2026-12-14 12:00:13';
 SELECT node, seconds, open, failed_dials, after_restore_s IS NULL FROM stalls ORDER BY t_from;
 UPDATE attempts SET t_end = '2026-12-14 12:00:03.5';
 UPDATE records SET payload=json_merge_patch(payload,'{"outcome":"timeout"}') WHERE source='client-a' AND (payload->>'seq') IN ('2','3');
 SELECT client, requests, timeouts, seconds, after_apply_s FROM outages;
 UPDATE records SET payload=json_merge_patch(payload,'{"outcome":"answer"}') WHERE source='client-a' AND (payload->>'seq') IN ('2','3');`
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), stalls).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "a,5.6,false,edge-1/web-69684cc769-x258p edge-3/web-d,true\na,6.0,true,NULL,true\na,2,2,1.0,1.0" {
		t.Fatal(string(data), err)
	}
	lab.CalibrationOnly = true
	if err := lab.Close(t.Context()); err != nil {
		t.Fatal(err)
	}
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), "SELECT valid,calibration_only FROM attempts;").CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "false,true" {
		t.Fatal(string(data), err)
	}
	broken := `UPDATE records SET payload=json_merge_patch(payload,'{"latency_ms":1e30}') WHERE source='client-a' AND (payload->>'seq')='0';
 SELECT delay_ms,last_v1_reply IS NULL,t_v2_after_reply IS NULL,overlapping_reply FROM switches;
 UPDATE records SET payload=json_merge_patch(payload,'{"latency_ms":1}') WHERE source='client-a' AND (payload->>'seq')='2';
 SELECT overlapping_reply IS NULL FROM switches;
 UPDATE records SET payload=json_merge_patch(payload,'{"latency_ms":1}') WHERE source='client-a' AND (payload->>'seq')='0';
 SELECT overlapping_reply IS FALSE FROM switches;`
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), broken).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "-250.0,true,true,true\ntrue\ntrue" {
		t.Fatal(string(data), err)
	}
	orders := `UPDATE run_files SET payload='{"WindowBoundMS":{"cloud":124,"a":124}}' WHERE name='clock-after'; SELECT switch_order FROM switches;
 UPDATE run_files SET payload='{"WindowBoundMS":{"cloud":124,"a":125}}' WHERE name='clock-after'; SELECT switch_order FROM switches;
 UPDATE run_files SET payload='{"first":{"a":"2026-12-14T12:00:02.500Z"},"final":{"a":true}}' WHERE name='convergence'; SELECT delay_ms, switch_order FROM switches;
 UPDATE run_files SET payload='{"WindowBoundMS":{"cloud":250,"a":250}}' WHERE name='clock-after'; SELECT switch_order FROM switches;
 DELETE FROM run_files WHERE name='clock-after'; SELECT clock_bound_ms IS NULL, switch_order IS NULL FROM switches;`
	data, err = exec.Command("duckdb", "-no-agent", "-noheader", "-csv", filepath.Join(root, "campaign.duckdb"), orders).CombinedOutput()
	if err != nil || strings.TrimSpace(string(data)) != "before\nundecided\n500.0,after\nundecided\ntrue,true" {
		t.Fatal(string(data), err)
	}
}
