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
	line, err := bufio.NewReaderSize(conn, 4096).ReadSlice('\n')
	if errors.Is(err, bufio.ErrBufferFull) {
		return nil, fmt.Errorf("%w: line longer than 4096 bytes", errMalformed)
	}
	return line, err
}

func runEcho(ctx context.Context, logger *slog.Logger) error {
	env, err := requireEnv("POD_NAME", "POD_IP", "NODE_NAME")
	if err != nil {
		return err
	}
	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp", fmt.Sprintf(":%d", port))
	if err != nil {
		return err
	}
	return serveEcho(ctx, listener, Identity{env[0], env[1], env[2]}, 256, logger)
}

func serveEcho(ctx context.Context, listener net.Listener, identity Identity, maxConcurrent int, logger *slog.Logger) error {
	go func() {
		<-ctx.Done()
		_ = listener.Close()
	}()

	inFlight := make(chan struct{}, maxConcurrent)
	for ctx.Err() == nil {
		conn, err := listener.Accept()
		if err != nil {
			if ctx.Err() == nil {
				return err
			}
			continue
		}
		select {
		case inFlight <- struct{}{}:
			go func() {
				defer func() { <-inFlight }()
				answer(conn, identity, logger)
			}()
		default:
			logger.Warn("echo server full, closing connection without answering", "remote", conn.RemoteAddr().String())
			_ = conn.Close()
		}
	}
	return nil
}

func answer(conn net.Conn, identity Identity, logger *slog.Logger) {
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(2 * time.Second))

	line, err := readOneLine(conn)
	var request EchoRequest
	if err == nil {
		err = json.Unmarshal(line, &request)
	}
	if err == nil {
		reply, _ := json.Marshal(EchoReply{Identity: identity, Request: request})
		_, err = conn.Write(append(reply, '\n'))
	}
	if err != nil {
		logger.Warn("echo exchange failed", "error", err, "remote", conn.RemoteAddr().String())
	}
}
