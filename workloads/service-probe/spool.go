package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"
)

type Recorder interface {
	Append(record any) error
}

type Spool struct {
	file  *os.File
	write sync.Mutex
}

func OpenSpool(path string) (*Spool, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return nil, fmt.Errorf("creating spool directory: %w", err)
	}

	file, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return nil, fmt.Errorf("opening spool file: %w", err)
	}
	return &Spool{file: file}, nil
}

func (spool *Spool) Append(record any) error {
	line, err := json.Marshal(record)
	if err != nil {
		return fmt.Errorf("encoding record: %w", err)
	}

	spool.write.Lock()
	defer spool.write.Unlock()

	if _, err := spool.file.Write(append(line, '\n')); err != nil {
		return fmt.Errorf("writing record: %w", err)
	}
	return spool.file.Sync()
}

func (spool *Spool) Close() error {
	return spool.file.Close()
}
