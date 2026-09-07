package main

import (
	"context"
	"encoding/json"
	"net"
	"testing"
	"time"
)

func TestTheEchoLineRoundTrips(t *testing.T) {
	sentAt := time.Date(2026, time.September, 7, 10, 0, 0, 123456789, time.UTC)

	request, err := ParseEchoRequestLine(FormatEchoRequestLine("run-1", 42, sentAt))
	if err != nil {
		t.Fatalf("the line the client writes must parse on the server: %v", err)
	}
	if request.RunID != "run-1" || request.Sequence != 42 || !request.SentAt.Equal(sentAt) {
		t.Fatalf("parsed %+v, so the reply would echo the wrong attempt", request)
	}
}

func TestAnEchoLineWithoutASentAtIsRejected(t *testing.T) {
	if _, err := ParseEchoRequestLine("run-1 42\n"); err == nil {
		t.Fatal("a two field line must be rejected rather than answered with a guessed sent-at")
	}
}

func TestAFullEchoServerClosesInsteadOfQueueing(t *testing.T) {
	listener := listenOnLoopback(t)
	server := EchoServer{
		Identity:      Identity{PodName: "echo", PodIP: "10.0.0.1", NodeName: "edge"},
		Clock:         SystemClock(),
		MaxConcurrent: 1,
		ReplyDeadline: 2 * time.Second,
		Logger:        quietLogger(),
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = server.Serve(ctx, listener) }()

	dialer := &net.Dialer{}
	occupying, err := dialer.DialContext(ctx, "tcp", listener.Addr().String())
	if err != nil {
		t.Fatalf("cannot occupy the only slot: %v", err)
	}
	defer func() { _ = occupying.Close() }()

	waitFor(t, "the first connection to be accepted", func() bool {
		conn, err := dialer.DialContext(ctx, "tcp", listener.Addr().String())
		if err != nil {
			return false
		}
		defer func() { _ = conn.Close() }()
		_ = conn.SetDeadline(time.Now().Add(200 * time.Millisecond))
		_, err = readOneLine(conn)
		return err != nil && ClassifyError(err) == errorClassClosedEarly
	})
}

func TestTheReplyCarriesTheRequestItAnswers(t *testing.T) {
	identity := Identity{PodName: "echo-abc", PodIP: "10.244.2.5", NodeName: "exp-edge-2"}
	listener := loopbackEchoServer(t, identity)

	conn, err := (&net.Dialer{}).DialContext(context.Background(), "tcp", listener.Addr().String())
	if err != nil {
		t.Fatalf("cannot reach the echo server: %v", err)
	}
	defer func() { _ = conn.Close() }()

	sentAt := time.Date(2026, time.September, 7, 10, 0, 0, 0, time.UTC)
	if _, err := conn.Write([]byte(FormatEchoRequestLine("run-9", 3, sentAt))); err != nil {
		t.Fatalf("cannot send: %v", err)
	}
	line, err := readOneLine(conn)
	if err != nil {
		t.Fatalf("no reply: %v", err)
	}

	var reply EchoReply
	if err := json.Unmarshal(line, &reply); err != nil {
		t.Fatalf("reply is not one json line: %v", err)
	}
	if reply.Responder() != identity {
		t.Fatalf("reply identity %+v would misattribute the responder", reply.Responder())
	}
	if reply.Request.RunID != "run-9" || reply.Request.Sequence != 3 || !reply.Request.SentAt.Equal(sentAt) {
		t.Fatalf("reply echoes %+v, not the request that was sent", reply.Request)
	}
	if _, err := readOneLine(conn); err == nil {
		t.Fatal("the server must close after one reply so the client cannot read a stale second line")
	}
}
