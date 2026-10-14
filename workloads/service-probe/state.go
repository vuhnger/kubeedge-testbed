package main

import (
	"context"
	"log/slog"
	"sync"
	"time"
)

const (
	recordKindState = "state"

	layerDNS       = "dns"
	layerEndpoints = "endpoints"
	layerMesh      = "mesh"
	layerConntrack = "conntrack"
)

type ServiceView struct {
	Namespace string `json:"namespace"`
	Name      string `json:"name"`
	Port      int    `json:"port"`
}

type LayerSample struct {
	Items     any
	Truncated bool
	Version   string
	Err       error
}

type Layer interface {
	Name() string
	Sample(ctx context.Context) LayerSample
}

type LayerSchedule struct {
	Layer    Layer
	Interval time.Duration
	Deadline time.Duration
}

type StateSettings struct {
	NodeName    string
	Environment string
	Service     ServiceView
	Clock       Clock
	Logger      *slog.Logger
}

type StateRecord struct {
	Kind            string      `json:"kind"`
	Layer           string      `json:"layer"`
	NodeName        string      `json:"nodeName"`
	Environment     string      `json:"environment"`
	ObservedAt      time.Time   `json:"observedAt"`
	MonotonicMillis int64       `json:"monotonicMillis"`
	LatencyMillis   float64     `json:"latencyMillis"`
	ErrorClass      string      `json:"errorClass"`
	Error           string      `json:"error"`
	Service         ServiceView `json:"service"`
	Version         string      `json:"version"`
	Items           any         `json:"items"`
	Truncated       bool        `json:"truncated"`
}

func SampleLayer(ctx context.Context, schedule LayerSchedule, settings StateSettings) StateRecord {
	sampleCtx, cancel := context.WithTimeout(ctx, schedule.Deadline)
	defer cancel()

	started := settings.Clock.Now()
	record := StateRecord{
		Kind:            recordKindState,
		Layer:           schedule.Layer.Name(),
		NodeName:        settings.NodeName,
		Environment:     settings.Environment,
		ObservedAt:      started.UTC(),
		MonotonicMillis: settings.Clock.MonotonicMillis(),
		Service:         settings.Service,
	}

	sample := schedule.Layer.Sample(sampleCtx)
	record.LatencyMillis = millisecondsOf(settings.Clock.Since(started))
	record.Items = itemsOrEmptyList(sample.Items)
	record.Truncated = sample.Truncated
	record.Version = sample.Version
	if sample.Err != nil {
		record.ErrorClass = ClassifyError(sample.Err)
		record.Error = sample.Err.Error()
	}
	return record
}

func itemsOrEmptyList(items any) any {
	if items == nil {
		return []struct{}{}
	}
	return items
}

// Samples are written separately from the request attempts
func RunState(ctx context.Context, schedules []LayerSchedule, settings StateSettings, recorder Recorder) {
	var layers sync.WaitGroup
	for _, schedule := range schedules {
		layers.Add(1)
		go func() {
			defer layers.Done()
			sampleUntilStopped(ctx, schedule, settings, recorder)
		}()
	}
	layers.Wait()
}

func sampleUntilStopped(ctx context.Context, schedule LayerSchedule, settings StateSettings, recorder Recorder) {
	ticker := time.NewTicker(schedule.Interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			record := SampleLayer(ctx, schedule, settings)
			if err := recorder.Append(record); err != nil {
				settings.Logger.Error("writing state sample failed", "layer", record.Layer, "error", err)
			}
		}
	}
}
