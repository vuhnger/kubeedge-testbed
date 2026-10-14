package main

import (
	"fmt"
	"syscall"
)

type StorageUsage struct {
	Path       string `json:"path"`
	TotalBytes uint64 `json:"totalBytes"`
	FreeBytes  uint64 `json:"freeBytes"`
}

func storageUsage(path string) (StorageUsage, error) {
	var statistics syscall.Statfs_t
	if err := syscall.Statfs(path, &statistics); err != nil {
		return StorageUsage{}, fmt.Errorf("statfs on %s: %w", path, err)
	}

	blockSize := uint64(statistics.Bsize)
	return StorageUsage{
		Path:       path,
		TotalBytes: statistics.Blocks * blockSize,
		FreeBytes:  statistics.Bavail * blockSize,
	}, nil
}
