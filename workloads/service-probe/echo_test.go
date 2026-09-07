package main

import (
	"context"
	"encoding/json"
	"net"
	"testing"
	"time"
)

func TestParseEchoRequestLine(t *testing.T) {
	sentAt := time.Date(2026, time.September, 7, 10, 0, 0, 123456789, time.UTC)
	cases := []struct {
		name    string
		line    string
		want    EchoRequest
		wantErr bool
	}{
		{
			name: "the line the client writes parses on the server",
			line: FormatEchoRequestLine("run-1", 42, sentAt),
			want: EchoRequest{RunID: "run-1", Sequence: 42, SentAt: sentAt},
		},
		{
			name:    "a two field line is rejected rather than answered with a guessed sent-at",
			line:    "run-1 42\n",
			wantErr: true,
		},
	}

	for _, testCase := range cases {
		t.Run(testCase.name, func(t *testing.T) {
			request, err := ParseEchoRequestLine(testCase.line)
			if (err != nil) != testCase.wantErr {
				t.Fatalf("got error %v, want error %v", err, testCase.wantErr)
			}
			if testCase.wantErr {
				return
			}
			if request.RunID != testCase.want.RunID || request.Sequence != testCase.want.Sequence || !request.SentAt.Equal(testCase.want.SentAt) {
				t.Fatalf("parsed %+v, so the reply would echo the wrong attempt", request)
			}
		})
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
	if reply.Identity != identity {
		t.Fatalf("reply identity %+v would misattribute the responder", reply.Identity)
	}
	if reply.Request.RunID != "run-9" || reply.Request.Sequence != 3 || !reply.Request.SentAt.Equal(sentAt) {
		t.Fatalf("reply echoes %+v, not the request that was sent", reply.Request)
	}
	if _, err := readOneLine(conn); err == nil {
		t.Fatal("the server must close after one reply so the client cannot read a stale second line")
	}
}
