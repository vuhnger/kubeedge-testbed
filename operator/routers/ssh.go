package routers

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"

	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"golang.org/x/crypto/ssh"
	"golang.org/x/crypto/ssh/knownhosts"
)

func SSHConfig(folder string) (*ssh.ClientConfig, error) {
	data, err := os.ReadFile(filepath.Join(folder, "id_ed25519"))
	if err != nil {
		return nil, err
	}
	key, err := ssh.ParsePrivateKey(data)
	if err != nil {
		return nil, err
	}
	verify, err := knownhosts.New(filepath.Join(folder, "known_hosts"))
	if err != nil {
		return nil, err
	}
	return &ssh.ClientConfig{User: "root", Auth: []ssh.AuthMethod{ssh.PublicKeys(key)}, HostKeyCallback: verify, HostKeyAlgorithms: []string{ssh.KeyAlgoED25519}}, nil
}

type SSH struct {
	Address string
	Config  *ssh.ClientConfig
}

func (s SSH) run(ctx context.Context, script string, output io.Writer) error {
	address := net.JoinHostPort(s.Address, "22")
	conn, err := new(net.Dialer).DialContext(ctx, "tcp", address)
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	defer func() { _ = conn.Close() }()
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	transport, channels, requests, err := ssh.NewClientConn(conn, address, s.Config)
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	client := ssh.NewClient(transport, channels, requests)
	defer func() { _ = client.Close() }()
	session, err := client.NewSession()
	if err != nil {
		return engine.Unaccounted{Err: err}
	}
	defer func() { _ = session.Close() }()
	var stderr bytes.Buffer
	session.Stdout, session.Stderr = output, &stderr
	if err := session.Run(script); err != nil {
		var exit *ssh.ExitError
		if !errors.As(err, &exit) {
			return engine.Unaccounted{Err: err}
		}
		return fmt.Errorf("%w: %s", err, strings.TrimSpace(stderr.String()))
	}
	return nil
}

func (s SSH) Command(ctx context.Context, script string) (string, error) {
	var out bytes.Buffer
	err := s.run(ctx, script, &out)
	return strings.TrimSpace(out.String()), err
}

var errInvalidRange = errors.New("remote log no longer contains the recorded range")

func (s SSH) CopyRange(ctx context.Context, path string, offset, length int64, w io.Writer) error {
	err := s.run(ctx, fmt.Sprintf("copy %s %d %d", path, offset, length), w)
	var exit *ssh.ExitError
	if errors.As(err, &exit) && exit.ExitStatus() == 3 {
		return errInvalidRange
	}
	return err
}
