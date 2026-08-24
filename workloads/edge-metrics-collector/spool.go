package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
)

type Spool struct {
	file *os.File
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

func (spool *Spool) Append(sample Sample) error {
	line, err := json.Marshal(sample)
	if err != nil {
		return fmt.Errorf("encoding sample: %w", err)
	}

	if _, err := spool.file.Write(append(line, '\n')); err != nil {
		return fmt.Errorf("writing sample: %w", err)
	}
	return spool.file.Sync()
}

func (spool *Spool) Close() error {
	return spool.file.Close()
}
