package main

import (
	"context"
	"net"
	"testing"
	"time"
)

func TestTheResolverDialsTheConfiguredServerNotResolvConf(t *testing.T) {
	server := startRecordingDNSServer(t, net.IPv4(10, 1, 2, 3))
	resolver := ResolverAt(server.address(), &net.Dialer{})

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	addresses, err := resolver.LookupHost(ctx, "echo.testbed-system.svc.cluster.local.")
	if err != nil {
		t.Fatalf("the lookup must reach the configured server: %v", err)
	}

	if server.queriesSeen() == 0 {
		t.Fatal("no query reached the configured server, so the probe would measure the node's resolv.conf instead of edgemesh dns")
	}
	if len(addresses) != 1 || addresses[0] != "10.1.2.3" {
		t.Fatalf("answer %v did not come from the configured server", addresses)
	}
}

func TestAServerThatNeverAnswersIsATimeout(t *testing.T) {
	silent, err := (&net.ListenConfig{}).ListenPacket(context.Background(), "udp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = silent.Close() }()
	resolver := ResolverAt(silent.LocalAddr().String(), &net.Dialer{})

	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	_, err = resolver.LookupHost(ctx, "echo.testbed-system.svc.cluster.local.")

	if got := ClassifyError(err); got != errorClassTimeout {
		t.Fatalf("classified as %q, want timeout; a silent dns server during a partition would be miscounted (%v)", got, err)
	}
}
