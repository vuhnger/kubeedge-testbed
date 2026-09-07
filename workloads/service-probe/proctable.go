package main

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

func scanProcTable(procRoot string, table string, consume func(line string) (keepGoing bool, err error)) error {
	path := filepath.Join(procRoot, table)
	file, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("%w: %s is missing", errUnavailable, path)
	}
	if err != nil {
		return fmt.Errorf("opening %s: %w", path, err)
	}
	defer func() { _ = file.Close() }()

	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		keepGoing, err := consume(scanner.Text())
		if err != nil {
			return fmt.Errorf("parsing %s: %w", path, err)
		}
		if !keepGoing {
			return nil
		}
	}
	if err := scanner.Err(); err != nil {
		return fmt.Errorf("reading %s: %w", path, err)
	}
	return nil
}
