package main

import (
	"context"
	"net"
	"os"
	"syscall"
	"testing"
	"time"
)

func loopbackProber(t *testing.T, listener net.Listener) Prober {
	t.Helper()
	dialer := &net.Dialer{}
	address := listener.Addr().(*net.TCPAddr)
	return Prober{
		Resolve:  resolveTo(address.IP.String()),
		Dial:     dialer.DialContext,
		Clock:    SystemClock(),
		Target:   Target{Name: "echo.testbed-system.svc.cluster.local", Port: address.Port, DNSServer: "169.254.96.16:53"},
		Deadline: time.Second,
		RunID:    "run-1",
		NodeName: "exp-edge-1",
		PodName:  "probe-1",
	}
}

func TestAnAttemptThatTimesOutInDnsNamesDnsAsTheFailedPhase(t *testing.T) {
	prober := loopbackProber(t, listenOnLoopback(t))
	prober.Resolve = resolveBlockingUntilCancelled
	prober.Deadline = 20 * time.Millisecond

	record := prober.Attempt(context.Background(), 1)

	if record.Outcome != outcomeFailure || record.FailedPhase != phaseDNS {
		t.Fatalf("outcome %q in phase %q would blame the wrong layer for a lookup that never answered", record.Outcome, record.FailedPhase)
	}
	if record.DNS.ErrorClass != errorClassTimeout || record.ErrorClass != errorClassTimeout {
		t.Fatalf("dns error class %q / %q would hide that the resolver was slow rather than negative", record.DNS.ErrorClass, record.ErrorClass)
	}
	if record.Connect.Address != "" {
		t.Fatalf("an attempt that never resolved must not report a connect address, got %q", record.Connect.Address)
	}
}

func TestARefusedConnectIsNotReportedAsATimeout(t *testing.T) {
	listener := listenOnLoopback(t)
	prober := loopbackProber(t, listener)
	_ = listener.Close()

	record := prober.Attempt(context.Background(), 1)

	if record.FailedPhase != phaseConnect {
		t.Fatalf("failed phase %q would blame dns or the response for a port nobody listens on", record.FailedPhase)
	}
	if record.Connect.ErrorClass != errorClassRefused {
		t.Fatalf("error class %q would make a dead backend look like a slow one", record.Connect.ErrorClass)
	}
	if record.DNS.ErrorClass != "" || len(record.DNS.Addresses) != 1 {
		t.Fatalf("the dns phase succeeded and must say so, got %+v", record.DNS)
	}
}

func TestTheResponderIdentityComesFromTheEchoLine(t *testing.T) {
	identity := Identity{PodName: "echo-abc", PodIP: "10.244.2.5", NodeName: "exp-edge-2"}
	listener := loopbackEchoServer(t, identity)
	prober := loopbackProber(t, listener)

	record := prober.Attempt(context.Background(), 7)

	if record.Outcome != outcomeSuccess {
		t.Fatalf("a served attempt must be a success, got %+v", record)
	}
	if record.Response.Responder != identity {
		t.Fatalf("responder %+v would misattribute which pod answered, want %+v", record.Response.Responder, identity)
	}
	if record.TotalLatencyMillis <= 0 || record.Response.LatencyMillis <= 0 {
		t.Fatalf("latencies %v/%v cannot be zero for a real round trip", record.TotalLatencyMillis, record.Response.LatencyMillis)
	}
	if record.Sequence != 7 || record.RunID != "run-1" {
		t.Fatalf("record identity %s/%d would not match the attempt that was sent", record.RunID, record.Sequence)
	}
}

func TestAReplyForAnotherSequenceIsMalformedNotASuccess(t *testing.T) {
	listener := listenOnLoopback(t)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer func() { _ = conn.Close() }()
		if _, err := readOneLine(conn); err != nil {
			return
		}
		_, _ = conn.Write([]byte(`{"podName":"x","podIP":"y","nodeName":"z","request":{"runId":"run-1","sequence":99}}` + "\n"))
	}()
	prober := loopbackProber(t, listener)

	record := prober.Attempt(context.Background(), 1)

	if record.FailedPhase != phaseResponse || record.Response.ErrorClass != errorClassMalformedResponse {
		t.Fatalf("a reply echoing another sequence must be malformed-response in the response phase, got %+v", record)
	}
}

func TestABackendThatClosesWithoutAnsweringIsNeitherATimeoutNorRefused(t *testing.T) {
	listener := listenOnLoopback(t)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		_ = conn.Close()
	}()
	prober := loopbackProber(t, listener)

	record := prober.Attempt(context.Background(), 1)

	if record.FailedPhase != phaseResponse {
		t.Fatalf("failed phase %q would blame connect for a backend that accepted and hung up", record.FailedPhase)
	}
	if class := record.Response.ErrorClass; class != errorClassClosedEarly && class != errorClassReset {
		t.Fatalf("error class %q would not separate a full echo server from a dead one", class)
	}
}

func TestASkippedTickIsRecordedRatherThanDropped(t *testing.T) {
	prober := loopbackProber(t, listenOnLoopback(t))
	prober.Resolve = resolveBlockingUntilCancelled
	prober.Deadline = 150 * time.Millisecond
	recorder := &memoryRecorder{}

	err := RunProbe(context.Background(), prober, recorder, ProbeSchedule{
		Interval:    5 * time.Millisecond,
		MaxInFlight: 1,
		Duration:    60 * time.Millisecond,
	}, quietLogger())
	if err != nil {
		t.Fatalf("the run failed: %v", err)
	}

	records := recorder.probeRecords()
	skipped := 0
	highestSequence := int64(0)
	for _, record := range records {
		if record.Outcome == outcomeSkipped {
			skipped++
			if record.ErrorClass != errorClassOverloaded {
				t.Fatalf("a skipped tick must say why, got %q", record.ErrorClass)
			}
		}
		highestSequence = max(highestSequence, record.Sequence)
	}
	if skipped == 0 {
		t.Fatal("with one slot and a blocked attempt the other ticks must be recorded as skipped, or the denominator lies")
	}
	if int64(len(records)) != highestSequence {
		t.Fatalf("%d records for %d ticks means ticks vanished from the spool", len(records), highestSequence)
	}
}

func TestClassifyErrorSeparatesTheNetworkFailures(t *testing.T) {
	cases := map[string]error{
		errorClassTimeout:     context.DeadlineExceeded,
		errorClassRefused:     &net.OpError{Op: "dial", Err: os.NewSyscallError("connect", syscall.ECONNREFUSED)},
		errorClassUnreachable: &net.OpError{Op: "dial", Err: os.NewSyscallError("connect", syscall.EHOSTUNREACH)},
		errorClassReset:       &net.OpError{Op: "read", Err: os.NewSyscallError("read", syscall.ECONNRESET)},
		errorClassNxdomain:    &net.DNSError{Err: "no such host", IsNotFound: true},
		errorClassServfail:    &net.DNSError{Err: "server misbehaving"},
		errorClassOther:       os.ErrPermission,
		errorClassUnavailable: errUnavailable,
	}
	for want, err := range cases {
		if got := ClassifyError(err); got != want {
			t.Errorf("%v classified as %q, want %q; the analysis would count it under the wrong cause", err, got, want)
		}
	}
	if got := ClassifyError(&net.DNSError{Err: "i/o timeout", IsTimeout: true}); got != errorClassTimeout {
		t.Errorf("a dns timeout classified as %q would look like a negative answer", got)
	}
}

func TestTheTargetIsQueriedWithATrailingDot(t *testing.T) {
	var asked string
	prober := loopbackProber(t, listenOnLoopback(t))
	prober.Resolve = func(_ context.Context, host string) ([]string, error) {
		asked = host
		return nil, &net.DNSError{Err: "no such host", IsNotFound: true}
	}

	record := prober.Attempt(context.Background(), 1)

	if asked != "echo.testbed-system.svc.cluster.local." {
		t.Fatalf("asked for %q, so the search list could rewrite the name", asked)
	}
	if record.DNS.ErrorClass != errorClassNxdomain {
		t.Fatalf("a negative answer must be nxdomain, got %q", record.DNS.ErrorClass)
	}
}
