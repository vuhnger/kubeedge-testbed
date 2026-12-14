package main

import (
	"encoding/json"
	"errors"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

type fakeClock struct {
	now time.Time
}

func (clock *fakeClock) read() time.Time {
	return clock.now
}

func (clock *fakeClock) sleepUntil(moment time.Time) {
	if moment.After(clock.now) {
		clock.now = moment
	}
}

func (clock *fakeClock) osloTime() string {
	oslo, _ := time.LoadLocation("Europe/Oslo")
	return clock.now.In(oslo).Format("15:04")
}

func osloDecember15(t *testing.T, hour, minute int) time.Time {
	t.Helper()
	oslo, err := time.LoadLocation("Europe/Oslo")
	if err != nil {
		t.Fatal(err)
	}
	return time.Date(2026, 12, 15, hour, minute, 0, 0, oslo)
}

func readScheduleOrFail(t *testing.T, runs string) campaignSchedule {
	t.Helper()
	schedule, err := readSchedule([]byte("campaign: pilot\nruns:" + runs + "\n"))
	if err != nil {
		t.Fatal(err)
	}
	return schedule
}

func recordRunSteps(clock *fakeClock, actions *[]string) runSteps {
	return runSteps{
		start: func(run string, waitForStart func()) error {
			*actions = append(*actions, "prepare "+run+" at "+clock.osloTime())
			waitForStart()
			*actions = append(*actions, "collectors "+run+" at "+clock.osloTime())
			return nil
		},
		finish: func(run string) error {
			*actions = append(*actions, "finish "+run+" at "+clock.osloTime())
			return nil
		},
	}
}

type journalLine struct {
	Run, Event, Cause string
}

func readJournal(t *testing.T, campaignDir string) []journalLine {
	t.Helper()
	var lines []journalLine
	for _, text := range strings.Split(strings.TrimSpace(readFile(t, filepath.Join(campaignDir, "runs.jsonl"))), "\n") {
		var line journalLine
		if err := json.Unmarshal([]byte(text), &line); err != nil {
			t.Fatalf("journal line %q: %v", text, err)
		}
		lines = append(lines, line)
	}
	return lines
}

func journalEvents(t *testing.T, campaignDir string) []string {
	t.Helper()
	var events []string
	for _, line := range readJournal(t, campaignDir) {
		events = append(events, line.Event+" "+line.Run)
	}
	return events
}

func TestFollowRunsEachRunAtItsTimes(t *testing.T) {
	campaignDir := t.TempDir()
	schedule := readScheduleOrFail(t, `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}`)
	clock := &fakeClock{now: osloDecember15(t, 11, 0)}
	var actions []string
	if err := follow(campaignDir, schedule, recordRunSteps(clock, &actions), clock.read, clock.sleepUntil); err != nil {
		t.Fatal(err)
	}
	if want := []string{"prepare r001 at 11:58", "collectors r001 at 12:00", "finish r001 at 13:00"}; !reflect.DeepEqual(actions, want) {
		t.Errorf("actions = %v, want %v", actions, want)
	}
	if got, want := journalEvents(t, campaignDir), []string{"started r001", "finished r001"}; !reflect.DeepEqual(got, want) {
		t.Errorf("journal = %v, want %v", got, want)
	}
}

func TestFollowSkipsAMissedRun(t *testing.T) {
	campaignDir := t.TempDir()
	schedule := readScheduleOrFail(t, `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
  - {name: r002, start: 2026-12-15 14:00, end: 2026-12-15 15:00}`)
	clock := &fakeClock{now: osloDecember15(t, 12, 10)}
	var actions []string
	if err := follow(campaignDir, schedule, recordRunSteps(clock, &actions), clock.read, clock.sleepUntil); err != nil {
		t.Fatal(err)
	}
	if want := []string{"prepare r002 at 13:58", "collectors r002 at 14:00", "finish r002 at 15:00"}; !reflect.DeepEqual(actions, want) {
		t.Errorf("actions = %v, want %v", actions, want)
	}
	if got, want := journalEvents(t, campaignDir), []string{"missed r001", "started r002", "finished r002"}; !reflect.DeepEqual(got, want) {
		t.Errorf("journal = %v, want %v", got, want)
	}
}

func TestFollowFinishesARunInterruptedByARestart(t *testing.T) {
	campaignDir := t.TempDir()
	writeFile(t, filepath.Join(campaignDir, "runs.jsonl"), `{"run":"r001","event":"started","time":"2026-12-15T12:00:05+01:00"}`+"\n")
	schedule := readScheduleOrFail(t, `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}`)
	clock := &fakeClock{now: osloDecember15(t, 13, 5)}
	var actions []string
	if err := follow(campaignDir, schedule, recordRunSteps(clock, &actions), clock.read, clock.sleepUntil); err != nil {
		t.Fatal(err)
	}
	if want := []string{"finish r001 at 13:05"}; !reflect.DeepEqual(actions, want) {
		t.Errorf("actions = %v, want %v", actions, want)
	}
	if got, want := journalEvents(t, campaignDir), []string{"started r001", "finished r001"}; !reflect.DeepEqual(got, want) {
		t.Errorf("journal = %v, want %v", got, want)
	}
}

func TestScheduleKeepsTheFirstCampaignFile(t *testing.T) {
	sourceDir, measureDir := t.TempDir(), t.TempDir()
	first := "campaign: pilot\nruns:\n  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}\n"
	second := "campaign: pilot\nruns:\n  - {name: r001, start: 2026-12-16 12:00, end: 2026-12-16 13:00}\n"
	writeFile(t, filepath.Join(sourceDir, "first.yaml"), first)
	writeFile(t, filepath.Join(sourceDir, "second.yaml"), second)
	var enabled []string
	enable := func(campaign string) error {
		enabled = append(enabled, campaign)
		return nil
	}
	for range 2 {
		if err := scheduleCampaign(filepath.Join(sourceDir, "first.yaml"), measureDir, enable); err != nil {
			t.Fatal(err)
		}
	}
	if err := scheduleCampaign(filepath.Join(sourceDir, "second.yaml"), measureDir, enable); err == nil {
		t.Error("a different file for the campaign pilot was accepted")
	}
	if got := readFile(t, filepath.Join(measureDir, "pilot", "schedule.yaml")); got != first {
		t.Errorf("kept schedule = %q, want the first file", got)
	}
	if want := []string{"pilot", "pilot"}; !reflect.DeepEqual(enabled, want) {
		t.Errorf("enabled %v, want %v", enabled, want)
	}
}

func TestFollowRecordsWhyARunWasMissed(t *testing.T) {
	campaignDir := t.TempDir()
	schedule := readScheduleOrFail(t, `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}`)
	clock := &fakeClock{now: osloDecember15(t, 12, 10)}
	var actions []string
	if err := follow(campaignDir, schedule, recordRunSteps(clock, &actions), clock.read, clock.sleepUntil); err != nil {
		t.Fatal(err)
	}
	journal := readJournal(t, campaignDir)
	if len(journal) != 1 || journal[0].Cause != "follow was not running at the start time" {
		t.Errorf("cause = %+v, want one missed line with the cause \"follow was not running at the start time\"", journal)
	}
}

func TestFollowRecordsAFailedStartAndGoesOn(t *testing.T) {
	campaignDir := t.TempDir()
	schedule := readScheduleOrFail(t, `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
  - {name: r002, start: 2026-12-15 14:00, end: 2026-12-15 15:00}`)
	clock := &fakeClock{now: osloDecember15(t, 11, 0)}
	var actions []string
	steps := recordRunSteps(clock, &actions)
	startOnRouters := steps.start
	steps.start = func(run string, waitForStart func()) error {
		if run == "r001" {
			return errors.New("edge-2: EdgeCore did not reconnect to CloudCore within 120 s")
		}
		return startOnRouters(run, waitForStart)
	}
	if err := follow(campaignDir, schedule, steps, clock.read, clock.sleepUntil); err != nil {
		t.Fatal(err)
	}
	journal := readJournal(t, campaignDir)
	if len(journal) == 0 || journal[0] != (journalLine{Run: "r001", Event: "missed", Cause: "edge-2: EdgeCore did not reconnect to CloudCore within 120 s"}) {
		t.Errorf("the journal does not record the failed start of r001: %+v", journal)
	}
	if want := []string{"prepare r002 at 13:58", "collectors r002 at 14:00", "finish r002 at 15:00"}; !reflect.DeepEqual(actions, want) {
		t.Errorf("after a failed start, actions = %v, want %v", actions, want)
	}
}
