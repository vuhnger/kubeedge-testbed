package main

import (
	"fmt"
	"time"
)

type Sampler interface {
	Sample(nodeName string, environment string, now time.Time) (Sample, error)
}

type NodeProbe struct {
	Proc        ProcFilesystem
	Storage     StorageProbe
	StoragePath string
	Processes   ProcessProbe
}

func (probe NodeProbe) Sample(nodeName string, environment string, now time.Time) (Sample, error) {
	sample, err := probe.Proc.Sample(nodeName, environment, now)
	if err != nil {
		return Sample{}, err
	}

	usage, err := probe.Storage.Usage(probe.StoragePath)
	if err != nil {
		return Sample{}, fmt.Errorf("reading storage: %w", err)
	}

	sample.Storage = usage

	processes, err := probe.Processes.Usage()
	if err != nil {
		return Sample{}, fmt.Errorf("reading process memory: %w", err)
	}
	sample.Processes = processes

	return sample, nil
}
