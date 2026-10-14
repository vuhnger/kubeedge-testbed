package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"time"
)

const (
	maxEchoLineBytes = 4096
	echoReplyTimeout = 2 * time.Second
)

type Identity struct {
	PodName  string `json:"podName"`
	PodIP    string `json:"podIP"`
	NodeName string `json:"nodeName"`
}

type EchoRequest struct {
	RunID    string `json:"runId"`
	Sequence int64  `json:"sequence"`
}

type EchoReply struct {
	Identity
	Request EchoRequest `json:"request"`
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
	MaxConcurrent int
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
			return stoppedOr(ctx, fmt.Errorf("accepting: %w", err))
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

func stoppedOr(ctx context.Context, failure error) error {
	select {
	case <-ctx.Done():
		return nil
	default:
		return failure
	}
}

func (server EchoServer) answer(conn net.Conn) {
	defer func() { _ = conn.Close() }()

	if err := conn.SetDeadline(time.Now().Add(echoReplyTimeout)); err != nil {
		server.Logger.Warn("cannot set deadline, closing", "error", err)
		return
	}

	line, err := readOneLine(conn)
	if err != nil {
		server.Logger.Warn("unreadable echo request", "error", err, "remote", conn.RemoteAddr().String())
		return
	}
	var request EchoRequest
	if err := json.Unmarshal(line, &request); err != nil {
		server.Logger.Warn("rejecting echo request", "error", err, "remote", conn.RemoteAddr().String())
		return
	}

	encoded, err := json.Marshal(EchoReply{Identity: server.Identity, Request: request})
	if err != nil {
		server.Logger.Error("cannot encode reply", "error", err)
		return
	}
	if _, err := conn.Write(append(encoded, '\n')); err != nil {
		server.Logger.Warn("reply not delivered", "error", err, "remote", conn.RemoteAddr().String())
	}
}
