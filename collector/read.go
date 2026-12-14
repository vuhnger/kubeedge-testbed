package main

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"syscall"
)

var errInvalidRange = errors.New("client log range no longer available")

func readClientLog(path, start, size string, out io.Writer) error {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Nlink != 1 {
		return errors.New("expected a regular client log")
	}
	offset, err := strconv.ParseInt(start, 10, 64)
	if err != nil || offset < 0 || offset > info.Size() {
		return errInvalidRange
	}
	if _, err := file.Seek(offset, io.SeekStart); err != nil {
		return err
	}
	remaining := info.Size() - offset
	if size != "" {
		count, err := strconv.ParseInt(size, 10, 64)
		if err != nil || count < 0 || count > remaining {
			return errInvalidRange
		}
		_, err = io.CopyN(out, file, count)
		if errors.Is(err, io.EOF) {
			return errInvalidRange
		}
		return err
	}
	digest := sha256.New()
	if _, err := io.CopyN(digest, file, remaining); err != nil {
		return err
	}
	_, err = fmt.Fprintf(out, "%d %x\n", remaining, digest.Sum(nil))
	return err
}
