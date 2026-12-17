package main

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func TestReadClientLog(t *testing.T) {
	t.Run("regular files", func(t *testing.T) {
		dir := t.TempDir()
		path := filepath.Join(dir, "log")
		if err := os.WriteFile(path, []byte("abc"), 0600); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(path, path+".link"); err != nil {
			t.Fatal(err)
		}
		var result bytes.Buffer
		for _, name := range []string{dir, path + ".link"} {
			if err := readClientLog(name, "0", "", &result); err == nil {
				t.Fatal("accepted", name)
			}
		}
		if err := readClientLog(path, "1", "", &result); err != nil || result.String() != fmt.Sprintf("2 %x\n", sha256.Sum256([]byte("bc"))) {
			t.Fatal(result.String(), err)
		}
		result.Reset()
		if err := readClientLog(path, "1", "1", &result); err != nil || result.String() != "b" {
			t.Fatal(result.String(), err)
		}
		if err := readClientLog(path, "2", "2", &result); !errors.Is(err, errInvalidRange) {
			t.Fatal("short range accepted")
		}
	})
}
