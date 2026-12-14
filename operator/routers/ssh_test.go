package routers_test

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/pem"
	"net"
	"os"
	"path/filepath"
	"testing"

	"github.com/vuhnger/kubeedge-testbed/operator/routers"
	"golang.org/x/crypto/ssh"
)

func TestSSHRejectsAChangedOrUnknownRouter(t *testing.T) {
	dir := t.TempDir()
	public, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	key, err := ssh.MarshalPrivateKey(private, "test")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "id_ed25519"), pem.EncodeToMemory(key), 0600); err != nil {
		t.Fatal(err)
	}
	pinned, err := ssh.NewPublicKey(public)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "known_hosts"), append([]byte("10.10.0.11 "), ssh.MarshalAuthorizedKey(pinned)...), 0600); err != nil {
		t.Fatal(err)
	}
	config, err := routers.SSHConfig(dir)
	if err != nil {
		t.Fatal(err)
	}
	other, _, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	changed, err := ssh.NewPublicKey(other)
	if err != nil {
		t.Fatal(err)
	}
	addr := &net.TCPAddr{IP: net.ParseIP("10.10.0.11"), Port: 22}
	if err := config.HostKeyCallback(addr.String(), addr, pinned); err != nil {
		t.Fatal(err)
	}
	if config.HostKeyCallback(addr.String(), addr, changed) == nil || config.HostKeyCallback("10.10.0.12:22", addr, pinned) == nil {
		t.Fatal("accepted untrusted host")
	}
}
