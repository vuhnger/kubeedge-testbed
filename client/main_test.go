package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func newTestProbe(url string, deadline time.Duration) *probe {
	return newProbe("client-1", url, deadline, nil)
}

func serveBody(body string) *httptest.Server {
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(body))
	}))
}

func TestProbeAnswers(t *testing.T) {
	t.Run("answer fields", func(t *testing.T) {
		server := serveBody(`{"version": "v2", "node": "edge-2"}`)
		defer server.Close()

		record := newTestProbe(server.URL, 2*time.Second).send(7, time.Now(), time.Now())

		if record.Outcome != "answer" || record.Version == nil || *record.Version != "v2" ||
			record.Node == nil || *record.Node != "edge-2" || record.Error != nil {
			t.Fatalf("record %+v, want an answer from v2 on edge-2 with no error", record)
		}
		if record.Client != "client-1" || record.Seq != 7 {
			t.Fatalf("record names client %q slot %d, want client-1 slot 7", record.Client, record.Seq)
		}
	})

	t.Run("invalid answer", func(t *testing.T) {
		cases := []struct {
			name   string
			status int
			body   string
			error  string
		}{
			{"status 503", http.StatusServiceUnavailable, `{"version": "v1", "node": "edge-1"}`, "http 503"},
			{"redirect", http.StatusFound, ``, "http 302"},
			{"invalid JSON", http.StatusOK, `{"version": `, "unexpected end of JSON input"},
			{"unknown version", http.StatusOK, `{"version": "v3", "node": "edge-1"}`, `invalid version "v3"`},
			{"empty node", http.StatusOK, `{"version": "v1", "node": ""}`, "missing node"},
			{"answer over the limit", http.StatusOK, `{"version": "v1", "node": "edge-1"}` + strings.Repeat(" ", 4096) + "x", "answer longer than 4096 bytes"},
		}
		for _, c := range cases {
			t.Run(c.name, func(t *testing.T) {
				server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
					if c.status == http.StatusFound {
						w.Header().Set("Location", "/elsewhere")
					}
					w.WriteHeader(c.status)
					_, _ = w.Write([]byte(c.body))
				}))
				defer server.Close()

				record := newTestProbe(server.URL, 2*time.Second).send(0, time.Now(), time.Now())

				if record.Outcome != "reset" || record.Error == nil || *record.Error != c.error {
					t.Fatalf("record %+v, want reset with error %q", record, c.error)
				}
			})
		}
	})
}

func TestProbeConnections(t *testing.T) {
	t.Run("closed port", func(t *testing.T) {
		record := newTestProbe(closedPortURL(t), 2*time.Second).send(0, time.Now(), time.Now())

		if record.Outcome != "refused" || record.Error == nil || !strings.Contains(*record.Error, "connection refused") {
			t.Fatalf("record %+v, want refused with the dial error", record)
		}
		if strings.Contains(*record.Error, "http://") {
			t.Fatalf("error %q names the request URL, want only the transport error", *record.Error)
		}
		if record.Version != nil || record.Node != nil {
			t.Fatalf("record %+v carries a version or node without an answer", record)
		}
	})

	t.Run("connection reset", func(t *testing.T) {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			connection, _, err := w.(http.Hijacker).Hijack()
			if err == nil {
				_ = connection.Close()
			}
		}))
		defer server.Close()

		record := newTestProbe(server.URL, 2*time.Second).send(0, time.Now(), time.Now())

		if record.Outcome != "reset" || record.Error == nil {
			t.Fatalf("record %+v, want reset with an error", record)
		}
	})

	t.Run("new connection", func(t *testing.T) {
		var connections atomic.Int64
		server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte(`{"version": "v1", "node": "edge-1"}`))
		}))
		server.Config.ConnState = func(_ net.Conn, state http.ConnState) {
			if state == http.StateNew {
				connections.Add(1)
			}
		}
		server.Start()
		defer server.Close()

		client := newTestProbe(server.URL, 2*time.Second)
		for seq := range int64(3) {
			if record := client.send(seq, time.Now(), time.Now()); record.Outcome != "answer" {
				t.Fatalf("slot %d: %+v, want an answer", seq, record)
			}
		}

		if got := connections.Load(); got != 3 {
			t.Fatalf("%d connections for 3 requests, want 3", got)
		}
	})
}

func TestProbeDial(t *testing.T) {
	deadlines := make(chan time.Time, 1)
	client := newTestProbe("http://192.0.2.1/", 200*time.Millisecond)
	client.dial = func(ctx context.Context, _, _ string) (net.Conn, error) {
		deadline, _ := ctx.Deadline()
		deadlines <- deadline
		<-ctx.Done()
		return nil, ctx.Err()
	}

	record := client.send(0, time.Now(), time.Now())
	returned := time.Now()

	if record.Outcome != "timeout" {
		t.Fatalf("record %+v, want timeout", record)
	}
	select {
	case deadline := <-deadlines:
		if deadline.IsZero() || deadline.After(returned) {
			t.Fatalf("dial deadline %v, want one no later than the request's end %v", deadline, returned)
		}
	case <-time.After(time.Second):
		t.Fatal("dial did not start within a second of the deadline")
	}
}

func TestProbeTiming(t *testing.T) {
	t.Run("deadline timeout", func(t *testing.T) {
		release := make(chan struct{})
		server := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { <-release }))
		defer server.Close()
		defer close(release)

		record := newTestProbe(server.URL, 100*time.Millisecond).send(0, time.Now(), time.Now())

		if record.Outcome != "timeout" || record.Error == nil {
			t.Fatalf("record %+v, want timeout with an error", record)
		}
		if record.LatencyMs < 100 || record.LatencyMs > 1000 {
			t.Fatalf("latency %.1f ms, want the 100 ms deadline", record.LatencyMs)
		}
	})

	t.Run("lag", func(t *testing.T) {
		server := serveBody(`{"version": "v1", "node": "edge-1"}`)
		defer server.Close()

		record := newTestProbe(server.URL, 2*time.Second).send(0, time.Now().Add(-250*time.Millisecond), time.Now())

		if record.LagMs < 250 || record.LagMs > 400 {
			t.Fatalf("lag %.1f ms, want about 250 ms", record.LagMs)
		}
		if _, err := time.Parse("2006-01-02T15:04:05.000Z", record.Sent); err != nil {
			t.Fatalf("sent %q is not UTC with milliseconds: %v", record.Sent, err)
		}
	})
}

func closedPortURL(t *testing.T) string {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	_ = listener.Close()
	return "http://" + address + "/"
}

func readLogLines(t *testing.T, log *bytes.Buffer) []map[string]any {
	t.Helper()
	var lines []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(log.String()), "\n") {
		var fields map[string]any
		if err := json.Unmarshal([]byte(line), &fields); err != nil {
			t.Fatalf("log line %q is not JSON: %v", line, err)
		}
		lines = append(lines, fields)
	}
	return lines
}

func TestProbeRun(t *testing.T) {
	t.Run("fixed slots", func(t *testing.T) {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			time.Sleep(600 * time.Millisecond)
			_, _ = w.Write([]byte(`{"version": "v1", "node": "edge-1"}`))
		}))
		defer server.Close()
		var log bytes.Buffer
		ctx, cancel := context.WithTimeout(context.Background(), 900*time.Millisecond)
		defer cancel()

		if err := newProbe("client-1", server.URL, 2*time.Second, &log).run(ctx, 200*time.Millisecond); err != nil {
			t.Fatal(err)
		}

		lines := readLogLines(t, &log)
		requests := lines[:len(lines)-1]
		if len(requests) != 5 {
			t.Fatalf("got %d requests in 900 ms at 200 ms slots, want 5 (slots 0 to 4)", len(requests))
		}
		for _, request := range requests {
			if request["outcome"] != "answer" || request["lag_ms"].(float64) >= 100 {
				t.Fatalf("request %v, want an answer that started less than half a slot late, not after the 600 ms answer before it", request)
			}
		}
	})

	t.Run("drain", func(t *testing.T) {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			time.Sleep(300 * time.Millisecond)
			_, _ = w.Write([]byte(`{"version": "v1", "node": "edge-1"}`))
		}))
		defer server.Close()
		var log bytes.Buffer
		ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
		defer cancel()

		if err := newProbe("client-1", server.URL, 2*time.Second, &log).run(ctx, 100*time.Millisecond); err != nil {
			t.Fatal(err)
		}

		lines := readLogLines(t, &log)
		if len(lines) != 3 {
			t.Fatalf("got %d lines, want answers for slots 0 and 1 and then the counts", len(lines))
		}
		for _, request := range lines[:2] {
			if request["outcome"] != "answer" {
				t.Fatalf("request %v was cut off instead of drained", request)
			}
		}
		for _, request := range lines[:2] {
			elapsed, ok := request["mono_ms"].(float64)
			if !ok || elapsed < request["seq"].(float64)*100 {
				t.Fatalf("missing monotonic send time: %v", request)
			}
		}
		counts := lines[2]
		if counts["client"] != "client-1" || counts["final"] != true || counts["slots"] != 2.0 || counts["completed"] != 2.0 {
			t.Fatalf("last line %v, want the final counts of client-1 with 2 slots and 2 completed", counts)
		}
	})
}

func TestProbeLogging(t *testing.T) {
	t.Run("log error", func(t *testing.T) {
		server := serveBody(`{"version": "v1", "node": "edge-1"}`)
		defer server.Close()
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		started := time.Now()

		err := newProbe("client-1", server.URL, 2*time.Second, failingWriter{}).run(ctx, 100*time.Millisecond)

		if err == nil || !strings.Contains(err.Error(), "no space left on device") {
			t.Fatalf("run returned %v, want the write error", err)
		}
		if elapsed := time.Since(started); elapsed > 3*time.Second {
			t.Fatalf("run kept sending for %v after the log failed, want it to stop at the next flush", elapsed)
		}
	})

	t.Run("flush interval", func(t *testing.T) {
		server := serveBody(`{"version": "v1", "node": "edge-1"}`)
		defer server.Close()
		var log lockedBuffer
		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan error)
		go func() { done <- newProbe("client-1", server.URL, 2*time.Second, &log).run(ctx, 100*time.Millisecond) }()

		time.Sleep(1300 * time.Millisecond)
		written := log.String()
		cancel()
		if err := <-done; err != nil {
			t.Fatal(err)
		}

		if !strings.Contains(written, `"seq":0,`) || strings.Contains(written, `"final"`) {
			t.Fatalf("log after 1.3 s holds %q, want slot 0 flushed and no final line yet", written)
		}
	})

	t.Run("log timeout", func(t *testing.T) {
		server := serveBody(`{"version": "v1", "node": "edge-1"}`)
		defer server.Close()
		release := make(chan struct{})
		defer close(release)
		probe := newProbe("client-1", server.URL, 2*time.Second, hangingWriter{release: release, then: io.Discard})
		probe.logDrainLimit = 200 * time.Millisecond
		ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
		defer cancel()
		started := time.Now()

		err := probe.run(ctx, 100*time.Millisecond)

		if err == nil || !strings.Contains(err.Error(), "did not finish writing") {
			t.Fatalf("run returned %v, want an error saying the log did not finish writing", err)
		}
		if elapsed := time.Since(started); elapsed > 2*time.Second {
			t.Fatalf("run took %v, want it to give up 200 ms after stopping", elapsed)
		}
	})
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) { return 0, errors.New("no space left on device") }

type lockedBuffer struct {
	mutex  sync.Mutex
	buffer bytes.Buffer
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mutex.Lock()
	defer b.mutex.Unlock()
	return b.buffer.Write(p)
}

func (b *lockedBuffer) String() string {
	b.mutex.Lock()
	defer b.mutex.Unlock()
	return b.buffer.String()
}

type hangingWriter struct {
	release chan struct{}
	then    io.Writer
}

func (w hangingWriter) Write(p []byte) (int, error) {
	<-w.release
	return w.then.Write(p)
}

func TestProbeLogBackpressure(t *testing.T) {
	t.Run("pending limit", func(t *testing.T) {
		var requests atomic.Int64
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			requests.Add(1)
			_, _ = w.Write([]byte(`{"version": "v1", "node": "edge-1"}`))
		}))
		defer server.Close()
		release := make(chan struct{})
		var log lockedBuffer
		probe := newProbe("client-1", server.URL, 2*time.Second, hangingWriter{release: release, then: &log})
		probe.pendingRecordLimit = 5
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		done := make(chan error)
		go func() { done <- probe.run(ctx, 10*time.Millisecond) }()

		time.Sleep(1500 * time.Millisecond)
		sent := requests.Load()
		close(release)
		err := <-done

		if sent > 40 {
			t.Fatalf("sent %d requests in 1.5 s while the log hung, want sending to stop once 5 records wait", sent)
		}
		if err == nil || !strings.Contains(err.Error(), "5 records") {
			t.Fatalf("run returned %v, want an error saying the log fell 5 records behind", err)
		}
		var counts finalRecord
		lines := strings.Split(strings.TrimSpace(log.String()), "\n")
		if jsonErr := json.Unmarshal([]byte(lines[len(lines)-1]), &counts); jsonErr != nil || !counts.Final {
			t.Fatalf("last line %q, want the final counts", lines[len(lines)-1])
		}
		if counts.Dropped == 0 || counts.Completed != counts.Slots || int64(len(lines)-1)+counts.Dropped != counts.Completed {
			t.Fatalf("counts %+v with %d request lines, want every completed request either written or counted as dropped", counts, len(lines)-1)
		}
	})
}

func TestRequestLog_finish(t *testing.T) {
	t.Run("full queue", func(t *testing.T) {
		release := make(chan struct{})
		var written lockedBuffer
		overloaded := false
		log := startRequestLog(hangingWriter{release: release, then: &written}, 1, 10*time.Millisecond, func() { overloaded = true })
		log.write(map[string]int{"seq": 0})
		time.Sleep(100 * time.Millisecond)
		log.write(map[string]int{"seq": 1})
		if len(log.records) != 1 {
			t.Fatalf("queue holds %d records while the log hangs, want it full with 1", len(log.records))
		}

		go func() {
			time.Sleep(100 * time.Millisecond)
			close(release)
		}()
		err := log.finish(map[string]bool{"final": true}, 2*time.Second)

		if err != nil || overloaded || log.dropped.Load() != 0 {
			t.Fatalf("finish returned %v, overloaded %v, dropped %d, want the last record queued behind the full queue", err, overloaded, log.dropped.Load())
		}
		if got := written.String(); got != "{\"seq\":0}\n{\"seq\":1}\n{\"final\":true}\n" {
			t.Fatalf("log holds %q, want both records and then the last one", got)
		}
	})
	t.Run("timeout", func(t *testing.T) {
		release := make(chan struct{})
		log := startRequestLog(hangingWriter{release: release, then: io.Discard}, 1, 10*time.Millisecond, func() {})
		log.write(map[string]int{"seq": 0})
		time.Sleep(100 * time.Millisecond)
		log.write(map[string]int{"seq": 1})

		err := log.finish(map[string]bool{"final": true}, 100*time.Millisecond)
		close(release)

		if err == nil {
			t.Fatal("finish returned no error, want a timeout while the log hangs")
		}
		select {
		case <-log.done:
		case <-time.After(2 * time.Second):
			t.Fatal("the log worker still runs 2 s after the log recovered, want it stopped")
		}
	})
}

func TestProbe_runSlots(t *testing.T) {
	t.Run("missed slots", func(t *testing.T) {
		ctx, release := context.WithTimeout(t.Context(), 10*time.Second)
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { <-ctx.Done() }))
		defer server.Close()
		defer release()
		var data bytes.Buffer
		probe := newProbe("edge-1", server.URL, 30*time.Second, &data)
		const total = int64(maxInFlight) + 2
		var slots int64
		stoppedAtLimit := false
		next := func(schedule context.Context, due time.Time) bool {
			if schedule.Err() != nil {
				return false
			}
			if slots == total {
				stoppedAtLimit = true
				release()
				return false
			}
			slots++
			return true
		}
		if err := probe.runSlots(ctx, 100*time.Millisecond, next); err != nil {
			t.Fatal(err)
		}
		if !stoppedAtLimit {
			t.Fatalf("scheduler stopped after %d slots before reaching its limit: %v", slots, ctx.Err())
		}
		rows := strings.Split(strings.TrimSpace(data.String()), "\n")
		var final finalRecord
		if err := json.Unmarshal([]byte(rows[len(rows)-1]), &final); err != nil || !final.Final || final.Slots != total || final.Missed != 2 || final.Dropped != 0 || final.Completed != int64(maxInFlight) || final.Slots != final.Completed+final.Missed {
			t.Fatal(err, final)
		}
		seen := map[int64]bool{}
		var dropped int64
		for _, line := range rows[:len(rows)-1] {
			var r requestRecord
			if err := json.Unmarshal([]byte(line), &r); err != nil || r.Seq < 0 || r.Seq >= final.Slots || seen[r.Seq] {
				t.Fatal(line, err)
			}
			seen[r.Seq] = true
			if r.Outcome == "dropped" {
				var missed missedSlot
				if err := json.Unmarshal([]byte(line), &missed); err != nil || missed.Due.IsZero() || missed.MonoMs != missed.Seq*100 || r.Sent != "" {
					t.Fatal("missed slot marked as sent", line)
				}
				dropped++
			}
		}
		if int64(len(seen)) != final.Slots || dropped != final.Missed {
			t.Fatal(len(seen), dropped, final)
		}
	})
	t.Run("shutdown between slots", func(t *testing.T) {
		ctx, stop := context.WithCancel(t.Context())
		defer stop()
		var data bytes.Buffer
		probe := newProbe("edge-1", "http://127.0.0.1", time.Second, &data)
		next := func(ctx context.Context, due time.Time) bool {
			if ctx.Err() != nil {
				return false
			}
			stop()
			return true
		}
		if err := probe.runSlots(ctx, 100*time.Millisecond, next); err != nil {
			t.Fatal(err)
		}
		var final finalRecord
		if err := json.Unmarshal(data.Bytes(), &final); err != nil || !final.Final || final.Slots != 0 || final.Missed != 0 {
			t.Fatal(data.String(), err)
		}
	})
}

func TestReserveRequest(t *testing.T) {
	t.Run("expired slot", func(t *testing.T) {
		permits := make(chan struct{}, 1)
		if reserveRequest(t.Context(), permits, time.Now()) || len(permits) != 0 {
			t.Fatal("admitted an expired request or leaked a permit")
		}
	})
	t.Run("reservation cancel", func(t *testing.T) {
		permits := make(chan struct{}, 1)
		ctx, cancel := context.WithCancel(t.Context())
		defer cancel()
		schedule := cancelOnReservation{Context: ctx, permits: permits, cancel: cancel}
		if reserveRequest(schedule, permits, time.Now().Add(time.Second)) || len(permits) != 0 || ctx.Err() != context.Canceled {
			t.Fatal("expected cancellation after acquiring the permit and no permit left in use")
		}
	})
	t.Run("brief saturation", func(t *testing.T) {
		busy := make(chan struct{}, 1)
		busy <- struct{}{}
		if reserveRequest(t.Context(), busy, time.Now().Add(-time.Second)) {
			t.Fatal("overcommitted a full slot")
		}
		ready := make(chan bool, 1)
		go func() { ready <- reserveRequest(t.Context(), busy, time.Now().Add(2*time.Second)) }()
		<-busy
		if !<-ready || len(busy) != 1 {
			t.Fatal("lost request after a permit became available")
		}
	})
}

type cancelOnReservation struct {
	context.Context
	permits <-chan struct{}
	cancel  context.CancelFunc
}

func (c cancelOnReservation) Err() error {
	if len(c.permits) > 0 {
		c.cancel()
	}
	return c.Context.Err()
}
