package main

import (
	"bufio"
	"context"
	"encoding/json"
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
	return bufio.NewReaderSize(conn, 4096).ReadSlice('\n')
}

func runEcho(ctx context.Context, _ *slog.Logger) error {
	env, err := requireEnv("POD_NAME", "POD_IP", "NODE_NAME")
	if err != nil {
		return err
	}
	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp", fmt.Sprintf(":%d", port))
	if err != nil {
		return err
	}
	return serveEcho(ctx, listener, Identity{env[0], env[1], env[2]})
}

func serveEcho(ctx context.Context, listener net.Listener, identity Identity) error {
	go func() {
		<-ctx.Done()
		_ = listener.Close()
	}()
	for ctx.Err() == nil {
		conn, err := listener.Accept()
		if err != nil {
			if ctx.Err() == nil {
				return err
			}
			continue
		}
		go answer(conn, identity)
	}
	return nil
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
