package routers

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/vuhnger/kubeedge-testbed/operator/engine"
	"os"
	"time"
)

type clients struct{}

func (clients) start(context.Context, recording) error { return nil }
func (clients) collect(ctx context.Context, r recording) error {
	local := r.path("client") + ".jsonl"
	id := "client-" + r.run
	if err := r.fetch(ctx, id, 0, local); err != nil {
		return err
	}
	if _, err := r.Command(ctx, "remove "+id); err != nil {
		return engine.Unaccounted{Err: err}
	}
	if err := checkRequests(local, r.name); err != nil {
		return err
	}
	return engine.WriteFile(local+".verified", nil)
}

type clientRecord struct {
	Missed                         int64
	Due                            time.Time
	Client                         string
	Final                          bool
	Slots, Completed, Dropped, Seq *int64
	Mono                           *int64 `json:"mono_ms"`
	Sent                           time.Time
	Outcome                        string
	Lag                            *float64 `json:"lag_ms"`
	Latency                        *float64 `json:"latency_ms"`
	Version, Node                  *string
}

func (r clientRecord) valid() bool {
	if r.Seq == nil || *r.Seq < 0 || r.Mono == nil || *r.Mono < 0 {
		return false
	}
	if r.Outcome == "dropped" {
		return !r.Due.IsZero() && r.Sent.IsZero() && r.Version == nil && r.Node == nil && r.Latency == nil
	}
	if r.Sent.IsZero() || r.Lag == nil || r.Latency == nil {
		return false
	}
	switch r.Outcome {
	case "answer":
		return r.Version != nil && (*r.Version == "v1" || *r.Version == "v2") && r.Node != nil && *r.Node != ""
	case "reset", "refused", "timeout":
		return r.Version == nil && r.Node == nil
	default:
		return false
	}
}

func checkRequests(path, node string) error {
	file, err := os.Open(path)
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()
	lines := bufio.NewScanner(file)
	seen := map[int64]bool{}
	var last, missed int64
	var drained bool
	for lines.Scan() {
		var r clientRecord
		if err := json.Unmarshal(lines.Bytes(), &r); err != nil {
			return err
		}
		if r.Client != node || drained {
			return fmt.Errorf("%s: unexpected client record", node)
		}
		if r.Final {
			count := int64(len(seen))
			drained = count > missed && r.Missed == missed && count == last+1 && r.Slots != nil && *r.Slots == count && r.Completed != nil && *r.Completed == count-missed && r.Dropped != nil && *r.Dropped == 0
			if !drained {
				return errors.New("incomplete client counts")
			}
			continue
		}
		if !r.valid() || seen[*r.Seq] {
			return errors.New("invalid or repeated request")
		}
		if r.Outcome == "dropped" {
			missed++
		}
		last = max(last, *r.Seq)
		seen[*r.Seq] = true
	}
	if err := lines.Err(); err != nil {
		return err
	}
	if !drained {
		return errors.New("missing client final count")
	}
	return nil
}
