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
	"syscall"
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
		if err := checkRunsLeaveTurnaround(schedule.runs[i-1], schedule.runs[i]); err != nil {
			return campaignSchedule{}, err
		}
	}
	return schedule, nil
}

func checkRunsLeaveTurnaround(a, b scheduledRun) error {
	if a.start.Before(b.end.Add(runTurnaround)) && b.start.Before(a.end.Add(runTurnaround)) {
		return fmt.Errorf("runs %s and %s leave less than %v between them", a.name, b.name, runTurnaround)
	}
	return nil
}

func readOtherCampaignRuns(measureDir, campaign string) ([]scheduledRun, error) {
	schedulePaths, err := filepath.Glob(filepath.Join(measureDir, "*", "schedule.yaml"))
	if err != nil {
		return nil, err
	}
	var runs []scheduledRun
	for _, schedulePath := range schedulePaths {
		content, err := os.ReadFile(schedulePath)
		if err != nil {
			return nil, err
		}
		other, err := readSchedule(content)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", schedulePath, err)
		}
		if other.campaign == campaign {
			continue
		}
		for _, run := range other.runs {
			run.name = other.campaign + "/" + run.name
			runs = append(runs, run)
		}
	}
	return runs, nil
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
	if err := keepSchedule(schedulePath, measureDir, schedule, content); err != nil {
		return err
	}
	return enable(schedule.campaign)
}

func keepSchedule(schedulePath, measureDir string, schedule campaignSchedule, content []byte) error {
	unlock, err := lockMeasureDir(measureDir)
	if err != nil {
		return err
	}
	defer unlock()
	otherRuns, err := readOtherCampaignRuns(measureDir, schedule.campaign)
	if err != nil {
		return err
	}
	for _, run := range schedule.runs {
		for _, otherRun := range otherRuns {
			if err := checkRunsLeaveTurnaround(run, otherRun); err != nil {
				return fmt.Errorf("%s clashes with another campaign: %w", schedulePath, err)
			}
		}
	}
	campaignDir := filepath.Join(measureDir, schedule.campaign)
	keptPath := filepath.Join(campaignDir, "schedule.yaml")
	if err := os.MkdirAll(campaignDir, 0o755); err != nil {
		return err
	}
	if err := publishNewFile(keptPath, content); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	kept, err := os.ReadFile(keptPath)
	if err != nil {
		return err
	}
	if !bytes.Equal(kept, content) {
		return fmt.Errorf("campaign %s already runs the schedule in %s; name the new schedule another campaign", schedule.campaign, keptPath)
	}
	return nil
}

func lockMeasureDir(measureDir string) (unlock func(), err error) {
	if err := os.MkdirAll(measureDir, 0o755); err != nil {
		return nil, err
	}
	lock, err := os.OpenFile(filepath.Join(measureDir, ".schedule.lock"), os.O_CREATE|os.O_RDWR, 0o644)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX); err != nil {
		return nil, errors.Join(err, lock.Close())
	}
	return func() { _ = lock.Close() }, nil
}

func publishNewFile(path string, content []byte) error {
	unpublished, err := os.CreateTemp(filepath.Dir(path), filepath.Base(path)+".*")
	if err != nil {
		return err
	}
	_, err = unpublished.Write(content)
	err = errors.Join(err, unpublished.Chmod(0o644), unpublished.Close())
	if err == nil {
		err = os.Link(unpublished.Name(), path)
	}
	return errors.Join(err, os.Remove(unpublished.Name()))
}

func appendJournal(campaignDir string, entry journalEntry) error {
	line, err := json.Marshal(entry)
	if err != nil {
		return err
	}
	journal, err := os.OpenFile(filepath.Join(campaignDir, journalName), os.O_APPEND|os.O_CREATE|os.O_RDWR, 0o644)
	if err != nil {
		return err
	}
	endsInsideALine, err := isInsideALine(journal)
	if err == nil && endsInsideALine {
		line = append([]byte("\n"), line...)
	}
	if err == nil {
		_, err = journal.Write(append(line, '\n'))
	}
	return errors.Join(err, journal.Close())
}

func isInsideALine(file *os.File) (bool, error) {
	info, err := file.Stat()
	if err != nil || info.Size() == 0 {
		return false, err
	}
	lastByte := make([]byte, 1)
	if _, err := file.ReadAt(lastByte, info.Size()-1); err != nil {
		return false, err
	}
	return lastByte[0] != '\n', nil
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
