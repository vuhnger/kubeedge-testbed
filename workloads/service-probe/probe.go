package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"strconv"
	"sync"
	"time"
)

const (
	recordKindProbe = "probe"
	transportTCP    = "tcp"

	outcomeSuccess = "success"
	outcomeFailure = "failure"
	outcomeSkipped = "skipped"

	phaseDNS      = "dns"
	phaseConnect  = "connect"
	phaseResponse = "response"
)

var errNoAddresses = errors.New("the resolver answered with no addresses")

type Target struct {
	Name      string `json:"name"`
	Port      int    `json:"port"`
	DNSServer string `json:"dnsServer"`
}

type phaseResult struct {
	LatencyMillis float64 `json:"latencyMillis"`
	ErrorClass    string  `json:"errorClass"`
	Error         string  `json:"error"`
}

type DNSPhase struct {
	Addresses []string `json:"addresses"`
	phaseResult
}

type ConnectPhase struct {
	Address string `json:"address"`
	phaseResult
}

type ResponsePhase struct {
	phaseResult
	Responder Identity `json:"responder"`
}

type ProbeRecord struct {
	Kind               string        `json:"kind"`
	RunID              string        `json:"runId"`
	NodeName           string        `json:"nodeName"`
	Sequence           int64         `json:"sequence"`
	SentAt             time.Time     `json:"sentAt"`
	MonotonicMillis    int64         `json:"monotonicMillis"`
	Transport          string        `json:"transport"`
	Target             Target        `json:"target"`
	DNS                DNSPhase      `json:"dns"`
	Connect            ConnectPhase  `json:"connect"`
	Response           ResponsePhase `json:"response"`
	TotalLatencyMillis float64       `json:"totalLatencyMillis"`
	Outcome            string        `json:"outcome"`
	FailedPhase        string        `json:"failedPhase"`
	ErrorClass         string        `json:"errorClass"`
}

var processStart = time.Now()

func monotonicMillis() int64 {
	return time.Since(processStart).Milliseconds()
}

func millisecondsOf(duration time.Duration) float64 {
	return float64(duration.Nanoseconds()) / float64(time.Millisecond)
}

type Prober struct {
	Resolve  ResolveFunc
	Target   Target
	Deadline time.Duration
	RunID    string
	NodeName string
}

func (prober Prober) newRecord(sequence int64, sentAt time.Time) ProbeRecord {
	return ProbeRecord{
		Kind:            recordKindProbe,
		RunID:           prober.RunID,
		NodeName:        prober.NodeName,
		Sequence:        sequence,
		SentAt:          sentAt.UTC(),
		MonotonicMillis: monotonicMillis(),
		Transport:       transportTCP,
		Target:          prober.Target,
		DNS:             DNSPhase{Addresses: []string{}},
	}
}

func (prober Prober) Skipped(sequence int64) ProbeRecord {
	record := prober.newRecord(sequence, time.Now())
	record.Outcome = outcomeSkipped
	record.ErrorClass = errorClassOverloaded
	return record
}

func (prober Prober) Attempt(ctx context.Context, sequence int64) ProbeRecord {
	attemptCtx, cancel := context.WithTimeout(ctx, prober.Deadline)
	defer cancel()

	started := time.Now()
	record := prober.newRecord(sequence, started)

	addresses, err := prober.resolveTarget(attemptCtx)
	record.DNS.Addresses = addresses
	record.DNS.LatencyMillis = millisecondsOf(time.Since(started))
	if err != nil {
		record.DNS.ErrorClass, record.DNS.Error = ClassifyError(err), err.Error()
		return prober.failed(record, started, phaseDNS, record.DNS.ErrorClass)
	}

	connectStarted := time.Now()
	record.Connect.Address = net.JoinHostPort(addresses[0], strconv.Itoa(prober.Target.Port))
	conn, err := (&net.Dialer{}).DialContext(attemptCtx, transportTCP, record.Connect.Address)
	record.Connect.LatencyMillis = millisecondsOf(time.Since(connectStarted))
	if err != nil {
		record.Connect.ErrorClass, record.Connect.Error = ClassifyError(err), err.Error()
		return prober.failed(record, started, phaseConnect, record.Connect.ErrorClass)
	}
	defer func() { _ = conn.Close() }()

	responseStarted := time.Now()
	reply, err := prober.exchange(attemptCtx, conn, sequence)
	record.Response.LatencyMillis = millisecondsOf(time.Since(responseStarted))
	if err != nil {
		record.Response.ErrorClass, record.Response.Error = ClassifyError(err), err.Error()
		return prober.failed(record, started, phaseResponse, record.Response.ErrorClass)
	}

	record.Response.Responder = reply.Identity
	record.TotalLatencyMillis = millisecondsOf(time.Since(started))
	record.Outcome = outcomeSuccess
	return record
}

func (prober Prober) failed(record ProbeRecord, started time.Time, phase string, errorClass string) ProbeRecord {
	record.TotalLatencyMillis = millisecondsOf(time.Since(started))
	record.Outcome = outcomeFailure
	record.FailedPhase = phase
	record.ErrorClass = errorClass
	return record
}

func (prober Prober) resolveTarget(ctx context.Context) ([]string, error) {
	addresses, err := prober.Resolve(ctx, fullyQualified(prober.Target.Name))
	if err != nil {
		return []string{}, err
	}
	if len(addresses) == 0 {
		return []string{}, errNoAddresses
	}
	return addresses, nil
}

func (prober Prober) exchange(ctx context.Context, conn net.Conn, sequence int64) (EchoReply, error) {
	if deadline, hasDeadline := ctx.Deadline(); hasDeadline {
		if err := conn.SetDeadline(deadline); err != nil {
			return EchoReply{}, fmt.Errorf("setting the connection deadline: %w", err)
		}
	}
	request, err := json.Marshal(EchoRequest{RunID: prober.RunID, Sequence: sequence})
	if err != nil {
		return EchoReply{}, fmt.Errorf("encoding the echo request: %w", err)
	}
	if _, err := conn.Write(append(request, '\n')); err != nil {
		return EchoReply{}, fmt.Errorf("sending the echo request: %w", err)
	}

	line, err := readOneLine(conn)
	if err != nil {
		return EchoReply{}, fmt.Errorf("reading the echo reply: %w", err)
	}
	var reply EchoReply
	if err := json.Unmarshal(line, &reply); err != nil {
		return EchoReply{}, fmt.Errorf("%w: %w", errMalformedResponse, err)
	}
	if reply.Request.RunID != prober.RunID || reply.Request.Sequence != sequence {
		return EchoReply{}, fmt.Errorf("%w: reply echoes run %q sequence %d, sent run %q sequence %d",
			errMalformedResponse, reply.Request.RunID, reply.Request.Sequence, prober.RunID, sequence)
	}
	return reply, nil
}

type ProbeSchedule struct {
	Interval    time.Duration
	MaxInFlight int
	Duration    time.Duration
}

type probeRun struct {
	spool      *Spool
	stop       context.CancelFunc
	firstError error
	failed     sync.Once
}

func (run *probeRun) record(record ProbeRecord) {
	if err := run.spool.Append(record); err != nil {
		run.failed.Do(func() {
			run.firstError = fmt.Errorf("writing probe record %d: %w", record.Sequence, err)
			run.stop()
		})
	}
}

// Resolves the name through DNS, connect to the resolves addresses over TCP and exchanges an echo request
// and check that reply matches the run id and seq
func RunProbe(ctx context.Context, prober Prober, spool *Spool, schedule ProbeSchedule, logger *slog.Logger) error {
	scheduling, stopScheduling := context.WithTimeout(ctx, schedule.Duration)
	defer stopScheduling()

	run := &probeRun{spool: spool, stop: stopScheduling}
	ticker := time.NewTicker(schedule.Interval)
	defer ticker.Stop()

	inFlight := make(chan struct{}, schedule.MaxInFlight)
	var attempts sync.WaitGroup
	var sequence int64

	for scheduling.Err() == nil {
		select {
		case <-scheduling.Done():
		case <-ticker.C:
			sequence++
			select {
			case inFlight <- struct{}{}:
				attempts.Add(1)
				go func(sequence int64) {
					defer attempts.Done()
					defer func() { <-inFlight }()
					run.record(prober.Attempt(ctx, sequence))
				}(sequence)
			default:
				run.record(prober.Skipped(sequence))
			}
		}
	}

	attempts.Wait()
	logger.Info("probe run ended", "run", prober.RunID, "attempts", sequence)
	return run.firstError
}
