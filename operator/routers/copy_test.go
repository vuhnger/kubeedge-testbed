package routers

import (
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type remoteLog struct {
	data         string
	descriptions int
}

func (r *remoteLog) Command(_ context.Context, command string) (string, error) {
	r.descriptions++
	if !strings.Contains(command, "tail -c +4") {
		return "", fmt.Errorf("wrong offset: %s", command)
	}
	return fmt.Sprintf("3 %x", sha256.Sum256([]byte("new"))), nil
}

func (r *remoteLog) CopyRange(_ context.Context, _ string, offset, length int64, w io.Writer) error {
	if offset != 3 || length != 3 {
		return fmt.Errorf("wrong byte range %d %d", offset, length)
	}
	_, err := io.WriteString(w, r.data)
	return err
}

func TestResumeCopiesOnlyTheVerifiedByteRange(t *testing.T) {
	target := filepath.Join(t.TempDir(), "edgecore.log")
	router := &remoteLog{}
	attempt := recording{Router: router}
	for _, bad := range []string{"ne", "bad", "newer"} {
		router.data = bad
		if err := attempt.fetch(t.Context(), edgeLog, 3, target); err == nil {
			t.Fatal("accepted", bad)
		}
		if _, err := os.Stat(target); !os.IsNotExist(err) {
			t.Fatal("published partial log")
		}
	}
	router.data = "new"
	for range 2 {
		if err := attempt.fetch(t.Context(), edgeLog, 3, target); err != nil {
			t.Fatal(err)
		}
	}
	data, err := os.ReadFile(target)
	if err != nil || string(data) != "new" || router.descriptions != 1 {
		t.Fatalf("%q %d %v", data, router.descriptions, err)
	}
}
