package main

import (
	"context"
	"encoding/json"
	"net"
	"testing"
	"time"
)

func TestAFullEchoServerClosesInsteadOfQueueing(t *testing.T) {
	listener := listenOnLoopback(t)
	server := EchoServer{
		Identity:      Identity{PodName: "echo", PodIP: "10.0.0.1", NodeName: "edge"},
		MaxConcurrent: 1,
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

	if _, err := conn.Write([]byte(`{"runId":"run-9","sequence":3}` + "\n")); err != nil {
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
	if reply.Identity != identity {
		t.Fatalf("reply identity %+v would misattribute the responder", reply.Identity)
	}
	if reply.Request != (EchoRequest{RunID: "run-9", Sequence: 3}) {
		t.Fatalf("reply echoes %+v, not the request that was sent", reply.Request)
	}
	if _, err := readOneLine(conn); err == nil {
		t.Fatal("the server must close after one reply so the client cannot read a stale second line")
	}
}

func TestARequestThatIsNotJSONGetsNoReply(t *testing.T) {
	listener := loopbackEchoServer(t, Identity{})

	conn, err := (&net.Dialer{}).DialContext(context.Background(), "tcp", listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()

	if _, err := conn.Write([]byte("run-9 3\n")); err != nil {
		t.Fatal(err)
	}
	if line, err := readOneLine(conn); err == nil {
		t.Fatalf("got reply %q for a request that does not parse", line)
	}
}
