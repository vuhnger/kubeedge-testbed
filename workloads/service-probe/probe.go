package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"sync"
	"time"
)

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

type ProbeRecord struct {
	Kind            string    `json:"kind"`
	RunID           string    `json:"runId"`
	NodeName        string    `json:"nodeName"`
	Sequence        int64     `json:"sequence"`
	SentAt          time.Time `json:"sentAt"`
	MonotonicMillis int64     `json:"monotonicMillis"`
	Transport       string    `json:"transport"`
	Target          Target    `json:"target"`
	DNS             struct {
		Addresses []string `json:"addresses"`
		phaseResult
	} `json:"dns"`
	Connect struct {
		Address string `json:"address"`
		phaseResult
	} `json:"connect"`
	Response struct {
		phaseResult
		Responder Identity `json:"responder"`
	} `json:"response"`
	TotalLatencyMillis float64 `json:"totalLatencyMillis"`
	Outcome            string  `json:"outcome"`
	FailedPhase        string  `json:"failedPhase"`
	ErrorClass         string  `json:"errorClass"`
}

type prober struct {
	resolve     func(context.Context, string) ([]string, error)
	target      Target
	runID       string
	node        string
	deadline    time.Duration
	interval    time.Duration
	maxInFlight int
}

func (p prober) newRecord(sequence int64) ProbeRecord {
	record := ProbeRecord{
		Kind: "probe", RunID: p.runID, NodeName: p.node, Sequence: sequence, SentAt: time.Now().UTC(),
		MonotonicMillis: time.Since(started).Milliseconds(), Transport: "tcp", Target: p.target,
	}
	record.DNS.Addresses = []string{}
	return record
}

func (p prober) attempt(ctx context.Context, sequence int64) ProbeRecord {
	ctx, cancel := context.WithTimeout(ctx, p.deadline)
	defer cancel()
	start := time.Now()
	record := p.newRecord(sequence)
	fail := func(phase string, result *phaseResult, err error) ProbeRecord {
		result.ErrorClass, result.Error = classifyError(err), err.Error()
		record.TotalLatencyMillis = millis(time.Since(start))
		record.Outcome, record.FailedPhase, record.ErrorClass = "failure", phase, result.ErrorClass
		return record
	}
	addresses, err := p.resolve(ctx, p.target.Name+".")
	if err == nil && len(addresses) == 0 {
		err = errors.New("the resolver answered with no addresses")
	}
	record.DNS.LatencyMillis = millis(time.Since(start))
	if err != nil {
		return fail("dns", &record.DNS.phaseResult, err)
	}
	record.DNS.Addresses = addresses
	phaseStart := time.Now()
	record.Connect.Address = net.JoinHostPort(addresses[0], strconv.Itoa(p.target.Port))
	conn, err := (&net.Dialer{}).DialContext(ctx, "tcp", record.Connect.Address)
	record.Connect.LatencyMillis = millis(time.Since(phaseStart))
	if err != nil {
		return fail("connect", &record.Connect.phaseResult, err)
	}
	defer func() { _ = conn.Close() }()
	phaseStart = time.Now()
	reply, err := p.exchange(ctx, conn, sequence)
	record.Response.LatencyMillis = millis(time.Since(phaseStart))
	if err != nil {
		return fail("response", &record.Response.phaseResult, err)
	}
	record.Response.Responder = reply.Identity
	record.TotalLatencyMillis = millis(time.Since(start))
	record.Outcome = "success"
	return record
}

func (p prober) exchange(ctx context.Context, conn net.Conn, sequence int64) (reply EchoReply, err error) {
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	request, _ := json.Marshal(EchoRequest{RunID: p.runID, Sequence: sequence})
	if _, err = conn.Write(append(request, '\n')); err != nil {
		return reply, err
	}
	line, err := readOneLine(conn)
	if err != nil {
		return reply, err
	}
	if err = json.Unmarshal(line, &reply); err != nil {
		return reply, fmt.Errorf("%w: %w", errMalformed, err)
	}
	if reply.Request.RunID != p.runID || reply.Request.Sequence != sequence {
		return reply, fmt.Errorf("%w: reply echoes run %q sequence %d", errMalformed, reply.Request.RunID, reply.Request.Sequence)
	}
	return reply, nil
}

func (p prober) run(ctx context.Context, spool *Spool, duration time.Duration) error {
	scheduling, stopScheduling := context.WithTimeout(ctx, duration)
	defer stopScheduling()
	ticker := time.NewTicker(p.interval)
	defer ticker.Stop()
	var writeError error
	var failed sync.Once
	record := func(record ProbeRecord) {
		if err := spool.Append(record); err != nil {
			failed.Do(func() {
				writeError = fmt.Errorf("writing probe record %d: %w", record.Sequence, err)
				stopScheduling()
			})
		}
	}
	inFlight := make(chan struct{}, p.maxInFlight)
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
					record(p.attempt(ctx, sequence))
				}(sequence)
			default:
				skipped := p.newRecord(sequence)
				skipped.Outcome, skipped.ErrorClass = "skipped", "overloaded"
				record(skipped)
			}
		}
	}
	attempts.Wait()
	return writeError
}

var safeRunID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)

func parseRequest(content string) (runID string, duration time.Duration, err error) {
	var profile string
	var seconds int
	_, err = fmt.Sscanf(content, "%s\n%s\n%d", &runID, &profile, &seconds)
	if err != nil || profile != "constant" || seconds <= 0 || !safeRunID.MatchString(runID) {
		return "", 0, fmt.Errorf("request must be a plain run id, the profile constant and a positive number of seconds: %w", err)
	}
	return runID, time.Duration(seconds) * time.Second, nil
}

func serveRequest(ctx context.Context, p prober, dir string, logger *slog.Logger) error {
	path := filepath.Join(dir, "request")
	content, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	if err := os.Remove(path); err != nil {
		return err
	}
	runID, duration, err := parseRequest(string(content))
	if err == nil {
		var spool *Spool
		if spool, err = OpenSpool(filepath.Join(dir, runID+".ndjson")); err == nil {
			defer spool.Close()
			p.runID = runID
			logger.Info("starting run", "run", runID, "duration", duration.String())
			err = p.run(ctx, spool, duration)
		}
	}
	if err != nil {
		logger.Error("request failed", "error", err)
	}
	return nil
}

func runProbe(ctx context.Context, logger *slog.Logger) error {
	env, err := requireEnv("NODE_NAME")
	if err != nil {
		return err
	}
	p := prober{
		resolve:     newResolver(dnsServer).LookupHost,
		target:      Target{Name: service + "." + namespace + ".svc.cluster.local", Port: port, DNSServer: dnsServer},
		node:        env[0],
		deadline:    time.Second,
		interval:    100 * time.Millisecond,
		maxInFlight: 32,
	}
	return every(ctx, 2*time.Second, func() error { return serveRequest(ctx, p, spoolDir+"/probe", logger) })
}

func newResolver(server string) *net.Resolver {
	return &net.Resolver{
		PreferGo: true,
		Dial: func(ctx context.Context, network string, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, network, server)
		},
	}
}
