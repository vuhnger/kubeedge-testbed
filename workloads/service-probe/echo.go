package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"strconv"
	"strings"
	"time"
)

const (
	echoRequestFieldCount = 3
	maxEchoLineBytes      = 4096
)

type Identity struct {
	PodName  string `json:"podName"`
	PodIP    string `json:"podIP"`
	NodeName string `json:"nodeName"`
}

type EchoRequest struct {
	RunID    string    `json:"runId"`
	Sequence int64     `json:"sequence"`
	SentAt   time.Time `json:"sentAt"`
}

type EchoReply struct {
	PodName    string      `json:"podName"`
	PodIP      string      `json:"podIP"`
	NodeName   string      `json:"nodeName"`
	ReceivedAt time.Time   `json:"receivedAt"`
	Request    EchoRequest `json:"request"`
}

func (reply EchoReply) Responder() Identity {
	return Identity{PodName: reply.PodName, PodIP: reply.PodIP, NodeName: reply.NodeName}
}

func FormatEchoRequestLine(runID string, sequence int64, sentAt time.Time) string {
	return fmt.Sprintf("%s %d %s\n", runID, sequence, sentAt.UTC().Format(time.RFC3339Nano))
}

func ParseEchoRequestLine(line string) (EchoRequest, error) {
	fields := strings.Fields(line)
	if len(fields) != echoRequestFieldCount {
		return EchoRequest{}, fmt.Errorf("%w: expected run id, sequence and sent-at, got %d fields", errMalformedResponse, len(fields))
	}
	sequence, err := strconv.ParseInt(fields[1], 10, 64)
	if err != nil {
		return EchoRequest{}, fmt.Errorf("%w: sequence %q: %w", errMalformedResponse, fields[1], err)
	}
	sentAt, err := time.Parse(time.RFC3339Nano, fields[2])
	if err != nil {
		return EchoRequest{}, fmt.Errorf("%w: sent-at %q: %w", errMalformedResponse, fields[2], err)
	}
	return EchoRequest{RunID: fields[0], Sequence: sequence, SentAt: sentAt}, nil
}

func readOneLine(conn net.Conn) ([]byte, error) {
	line, err := bufio.NewReaderSize(conn, maxEchoLineBytes).ReadSlice('\n')
	if errors.Is(err, bufio.ErrBufferFull) {
		return nil, fmt.Errorf("%w: line longer than %d bytes", errMalformedResponse, maxEchoLineBytes)
	}
	return line, err
}

type EchoServer struct {
	Identity      Identity
	Clock         Clock
	MaxConcurrent int
	ReplyDeadline time.Duration
	Logger        *slog.Logger
}

func (server EchoServer) Serve(ctx context.Context, listener net.Listener) error {
	go func() {
		<-ctx.Done()
		_ = listener.Close()
	}()

	inFlight := make(chan struct{}, server.MaxConcurrent)
	for {
		conn, err := listener.Accept()
		if err != nil {
			return unlessStopped(ctx, fmt.Errorf("accepting: %w", err))
		}
		select {
		case inFlight <- struct{}{}:
			go func() {
				defer func() { <-inFlight }()
				server.answer(conn)
			}()
		default:
			server.Logger.Warn("echo server full, closing connection without answering", "remote", conn.RemoteAddr().String())
			_ = conn.Close()
		}
	}
}

func unlessStopped(ctx context.Context, failure error) error {
	select {
	case <-ctx.Done():
		return nil
	default:
		return failure
	}
}

func (server EchoServer) answer(conn net.Conn) {
	defer func() { _ = conn.Close() }()

	if err := conn.SetDeadline(server.Clock.Now().Add(server.ReplyDeadline)); err != nil {
		server.Logger.Warn("cannot set deadline, closing", "error", err)
		return
	}

	line, err := readOneLine(conn)
	if err != nil {
		server.Logger.Warn("unreadable echo request", "error", err, "remote", conn.RemoteAddr().String())
		return
	}
	request, err := ParseEchoRequestLine(string(line))
	if err != nil {
		server.Logger.Warn("rejecting echo request", "error", err, "remote", conn.RemoteAddr().String())
		return
	}

	reply := EchoReply{
		PodName:    server.Identity.PodName,
		PodIP:      server.Identity.PodIP,
		NodeName:   server.Identity.NodeName,
		ReceivedAt: server.Clock.Now().UTC(),
		Request:    request,
	}
	encoded, err := json.Marshal(reply)
	if err != nil {
		server.Logger.Error("cannot encode reply", "error", err)
		return
	}
	if _, err := conn.Write(append(encoded, '\n')); err != nil {
		server.Logger.Warn("reply not delivered", "error", err, "remote", conn.RemoteAddr().String())
	}
}
