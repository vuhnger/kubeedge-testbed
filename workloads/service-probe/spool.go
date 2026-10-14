package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sync"
)

type Spool struct {
	mu   sync.Mutex
	file *os.File
}

func OpenSpool(path string) (*Spool, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return nil, err
	}
	file, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return nil, err
	}
	return &Spool{file: file}, nil
}

func (spool *Spool) Append(record any) error {
	line, err := json.Marshal(record)
	if err != nil {
		return err
	}
	spool.mu.Lock()
	defer spool.mu.Unlock()
	if _, err := spool.file.Write(append(line, '\n')); err != nil {
		return err
	}
	return spool.file.Sync()
}

func (spool *Spool) Close() {
	_ = spool.file.Close()
}
