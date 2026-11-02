package main

import (
	"bufio"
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

type Identity struct {
	PodName string `json:"podName"`
	PodIP   string `json:"podIP"`
}

type EchoRequest struct {
	RunID    string `json:"runId"`
	Sequence int64  `json:"sequence"`
}

type EchoReply struct {
	Identity
	Request EchoRequest `json:"request"`
}

type phaseResult struct {
	LatencyMillis float64 `json:"latencyMillis"`
	Error         string  `json:"error"`
}

type ProbeRecord struct {
	Kind            string      `json:"kind"`
	NodeName        string      `json:"nodeName"`
	SentAt          time.Time   `json:"sentAt"`
	MonotonicMillis int64       `json:"monotonicMillis"`
	DNS             phaseResult `json:"dns"`
	Connect         phaseResult `json:"connect"`
	Response        struct {
		phaseResult
		Responder Identity `json:"responder"`
	} `json:"response"`
	Outcome string `json:"outcome"`
}

type prober struct {
	resolve  func(context.Context, string) ([]string, error)
	host     string
	port     int
	runID    string
	node     string
	deadline time.Duration
	interval time.Duration
}

func readOneLine(conn net.Conn) ([]byte, error) {
	return bufio.NewReaderSize(conn, 4096).ReadSlice('\n')
}

func runEcho(ctx context.Context, _ *slog.Logger, _ string) error {
	name, err := os.Hostname()
	if err != nil {
		return err
	}
	identity := Identity{name, os.Getenv("POD_IP")}
	if identity.PodIP == "" {
		return errors.New("environment variable POD_IP must be set")
	}
	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp", fmt.Sprintf(":%d", port))
	if err != nil {
		return err
	}
	return serveEcho(ctx, listener, identity)
}

func serveEcho(ctx context.Context, listener net.Listener, identity Identity) error {
	go func() {
		<-ctx.Done()
		_ = listener.Close()
	}()
	for {
		conn, err := listener.Accept()
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}
		go answer(conn, identity)
	}
}

func answer(conn net.Conn, identity Identity) {
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(2 * time.Second))
	line, err := readOneLine(conn)
	var request EchoRequest
	if err == nil && json.Unmarshal(line, &request) == nil {
		reply, _ := json.Marshal(EchoReply{Identity: identity, Request: request})
		_, _ = conn.Write(append(reply, '\n'))
	}
}

func (p prober) attempt(ctx context.Context, sequence int64) ProbeRecord {
	ctx, cancel := context.WithTimeout(ctx, p.deadline)
	defer cancel()
	record := ProbeRecord{Kind: "probe", NodeName: p.node, SentAt: time.Now().UTC(), MonotonicMillis: time.Since(started).Milliseconds()}
	var addresses []string
	var conn net.Conn
	var reply EchoReply
	defer func() {
		if conn != nil {
			_ = conn.Close()
		}
	}()
	phases := []struct {
		result *phaseResult
		run    func() error
	}{
		{&record.DNS, func() (err error) {
			if addresses, err = p.resolve(ctx, p.host+"."); err == nil && len(addresses) == 0 {
				err = errors.New("the resolver answered with no addresses")
			}
			return err
		}},
		{&record.Connect, func() (err error) {
			conn, err = (&net.Dialer{}).DialContext(ctx, "tcp", net.JoinHostPort(addresses[0], strconv.Itoa(p.port)))
			return err
		}},
		{&record.Response.phaseResult, func() (err error) {
			reply, err = p.exchange(ctx, conn, sequence)
			return err
		}},
	}
	for _, phase := range phases {
		start := time.Now()
		err := phase.run()
		phase.result.LatencyMillis = millis(time.Since(start))
		if err != nil {
			phase.result.Error = err.Error()
			record.Outcome = "failure"
			return record
		}
	}
	record.Response.Responder = reply.Identity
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
		return reply, fmt.Errorf("malformed response: %w", err)
	}
	if reply.Request.RunID != p.runID || reply.Request.Sequence != sequence {
		return reply, fmt.Errorf("malformed response: reply echoes run %q sequence %d", reply.Request.RunID, reply.Request.Sequence)
	}
	return reply, nil
}

func (p prober) run(ctx context.Context, spool *os.File) error {
	scheduling, stop := context.WithCancelCause(ctx)
	defer stop(nil)
	var attempts sync.WaitGroup
	var sequence int64
	every(scheduling, p.interval, func() {
		sequence++
		current := sequence
		attempts.Go(func() {
			if err := appendRecord(spool, p.attempt(context.WithoutCancel(ctx), current)); err != nil {
				stop(fmt.Errorf("writing a probe record: %w", err))
			}
		})
	})
	attempts.Wait()
	if cause := context.Cause(scheduling); cause != context.Cause(ctx) {
		return cause
	}
	return nil
}

var safeRunID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)

func runProbe(ctx context.Context, _ *slog.Logger, node string) error {
	if len(os.Args) != 3 || !safeRunID.MatchString(os.Args[2]) {
		return errors.New("usage: service-probe probe <run id>")
	}
	spool, err := openSpool(filepath.Join(spoolDir, "probe", os.Args[2]+".ndjson"))
	if err != nil {
		return err
	}
	defer func() { _ = spool.Close() }()
	return prober{
		resolve:  newResolver(dnsServer).LookupHost,
		host:     service + "." + namespace + ".svc.cluster.local",
		port:     port,
		runID:    os.Args[2],
		node:     node,
		deadline: time.Second,
		interval: 100 * time.Millisecond,
	}.run(ctx, spool)
}

func newResolver(server string) *net.Resolver {
	return &net.Resolver{
		PreferGo: true,
		Dial: func(ctx context.Context, network string, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, network, server)
		},
	}
}
