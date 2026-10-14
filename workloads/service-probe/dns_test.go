package main

import (
	"context"
	"net"
	"testing"
	"time"
)

func TestTheResolverQueriesTheConfiguredServerAndASilentOneIsATimeout(t *testing.T) {
	silent, err := (&net.ListenConfig{}).ListenPacket(context.Background(), "udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = silent.Close() }()

	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	_, lookupErr := ResolverAt(silent.LocalAddr().String()).LookupHost(ctx, "echo.testbed-system.svc.cluster.local.")

	_ = silent.SetReadDeadline(time.Now().Add(time.Second))
	if _, _, err := silent.ReadFrom(make([]byte, 512)); err != nil {
		t.Fatalf("no query reached the configured server, so the probe would measure the node's resolv.conf: %v", err)
	}
	if got := ClassifyError(lookupErr); got != errorClassTimeout {
		t.Fatalf("classified as %q, want timeout; a silent dns server during a partition would be miscounted (%v)", got, lookupErr)
	}
}
