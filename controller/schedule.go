package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"time"

	"go.yaml.in/yaml/v3"
)

const (
	scheduleTimeLayout = "2006-01-02 15:04"
	prepareLead        = 7 * time.Minute
	finishAllowance    = 5 * time.Minute
	runTurnaround      = finishAllowance + prepareLead
	journalName        = "runs.jsonl"
)

type runSteps struct {
	start  func(run string, waitForStart func()) error
	finish func(run string) error
	abort  func(run string) error
}

type journalEntry struct {
	Run   string    `json:"run"`
	Event string    `json:"event"`
	Time  time.Time `json:"time"`
	Cause string    `json:"cause,omitempty"`
}

type scheduledRun struct {
	name  string
	start time.Time
	end   time.Time
}

type campaignSchedule struct {
	campaign string
	runs     []scheduledRun
}

func readSchedule(content []byte) (campaignSchedule, error) {
	var file struct {
		Campaign string
		Runs     []struct {
			Name  string
			Start string
			End   string
		}
	}
	if err := yaml.Unmarshal(content, &file); err != nil {
		return campaignSchedule{}, err
	}
	oslo, err := time.LoadLocation("Europe/Oslo")
	if err != nil {
		return campaignSchedule{}, err
	}
	if !namePattern.MatchString(file.Campaign) {
		return campaignSchedule{}, fmt.Errorf("campaign %q is not named with letters, digits, - and _", file.Campaign)
	}
	schedule := campaignSchedule{campaign: file.Campaign}
	names := map[string]bool{}
	for _, run := range file.Runs {
		if !namePattern.MatchString(run.Name) || names[run.Name] {
			return campaignSchedule{}, fmt.Errorf("run %q is not a unique name of letters, digits, - and _", run.Name)
		}
		names[run.Name] = true
		start, err := time.ParseInLocation(scheduleTimeLayout, run.Start, oslo)
		if err != nil {
			return campaignSchedule{}, err
		}
		end, err := time.ParseInLocation(scheduleTimeLayout, run.End, oslo)
		if err != nil {
			return campaignSchedule{}, err
		}
		if !end.After(start) {
			return campaignSchedule{}, fmt.Errorf("run %s ends at or before its start", run.Name)
		}
		schedule.runs = append(schedule.runs, scheduledRun{name: run.Name, start: start, end: end})
	}
	slices.SortFunc(schedule.runs, func(a, b scheduledRun) int { return a.start.Compare(b.start) })
	for i := 1; i < len(schedule.runs); i++ {
		if schedule.runs[i].start.Before(schedule.runs[i-1].end.Add(runTurnaround)) {
			return campaignSchedule{}, fmt.Errorf("run %s starts less than %v after run %s ends", schedule.runs[i].name, runTurnaround, schedule.runs[i-1].name)
		}
	}
	return schedule, nil
}

func scheduleCampaign(schedulePath, measureDir string, enable func(campaign string) error) error {
	content, err := os.ReadFile(schedulePath)
	if err != nil {
		return err
	}
	schedule, err := readSchedule(content)
	if err != nil {
		return fmt.Errorf("%s: %w", schedulePath, err)
	}
	campaignDir := filepath.Join(measureDir, schedule.campaign)
	keptPath := filepath.Join(campaignDir, "schedule.yaml")
	if err := os.MkdirAll(campaignDir, 0o755); err != nil {
		return err
	}
	if err := writeNewFile(keptPath, content); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	kept, err := os.ReadFile(keptPath)
	if err != nil {
		return err
	}
	if !bytes.Equal(kept, content) {
		return fmt.Errorf("campaign %s already runs the schedule in %s; name the new schedule another campaign", schedule.campaign, keptPath)
	}
	return enable(schedule.campaign)
}

func writeNewFile(path string, content []byte) error {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	_, err = file.Write(content)
	return errors.Join(err, file.Close())
}

func appendJournal(campaignDir string, entry journalEntry) error {
	line, err := json.Marshal(entry)
	if err != nil {
		return err
	}
	journal, err := os.OpenFile(filepath.Join(campaignDir, journalName), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	_, err = journal.Write(append(line, '\n'))
	return errors.Join(err, journal.Close())
}

func readLastEvents(campaignDir string) (map[string]string, error) {
	content, err := os.ReadFile(filepath.Join(campaignDir, journalName))
	if errors.Is(err, fs.ErrNotExist) {
		return map[string]string{}, nil
	}
	if err != nil {
		return nil, err
	}
	lastEvents := map[string]string{}
	lines := bytes.Split(bytes.TrimSpace(content), []byte("\n"))
	for number, line := range lines {
		if len(line) == 0 {
			continue
		}
		var entry journalEntry
		if err := json.Unmarshal(line, &entry); err != nil {
			if isTornByACrash := number == len(lines)-1; isTornByACrash {
				break
			}
			return nil, fmt.Errorf("%s line %d: %w", journalName, number+1, err)
		}
		lastEvents[entry.Run] = entry.Event
	}
	return lastEvents, nil
}

func follow(campaignDir string, schedule campaignSchedule, steps runSteps, now func() time.Time, sleepUntil func(time.Time)) error {
	lastEvents, err := readLastEvents(campaignDir)
	if err != nil {
		return err
	}
	for _, run := range schedule.runs {
		switch lastEvents[run.name] {
		case "finished", "missed":
			continue
		case "started":
		case "preparing":
			if err := steps.abort(run.name); err != nil {
				return err
			}
			fallthrough
		default:
			if !now().Before(run.start) {
				missed := journalEntry{Run: run.name, Event: "missed", Time: now(), Cause: "follow was not running at the start time"}
				if err := appendJournal(campaignDir, missed); err != nil {
					return err
				}
				continue
			}
			sleepUntil(run.start.Add(-prepareLead))
			if err := appendJournal(campaignDir, journalEntry{Run: run.name, Event: "preparing", Time: now()}); err != nil {
				return err
			}
			if err := steps.start(run.name, func() { sleepUntil(run.start) }); err != nil {
				failed := journalEntry{Run: run.name, Event: "missed", Time: now(), Cause: err.Error()}
				if err := appendJournal(campaignDir, failed); err != nil {
					return err
				}
				continue
			}
			if err := appendJournal(campaignDir, journalEntry{Run: run.name, Event: "started", Time: now()}); err != nil {
				return err
			}
		}
		sleepUntil(run.end)
		if err := steps.finish(run.name); err != nil {
			return err
		}
		if err := appendJournal(campaignDir, journalEntry{Run: run.name, Event: "finished", Time: now()}); err != nil {
			return err
		}
	}
	return nil
}
