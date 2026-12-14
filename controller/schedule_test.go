package main

import (
	"os"
	"testing"
	"time"
)

func TestReadScheduleReadsOsloTimes(t *testing.T) {
	schedule, err := readSchedule([]byte(`campaign: pilot
runs:
  - name: r001
    start: 2026-12-15 12:00
    end: 2026-12-15 13:00
`))
	if err != nil {
		t.Fatal(err)
	}
	if schedule.campaign != "pilot" || len(schedule.runs) != 1 || schedule.runs[0].name != "r001" {
		t.Fatalf("schedule = %+v", schedule)
	}
	if want := time.Date(2026, 12, 15, 11, 0, 0, 0, time.UTC); !schedule.runs[0].start.Equal(want) {
		t.Errorf("start = %v, want %v", schedule.runs[0].start.UTC(), want)
	}
	if want := time.Date(2026, 12, 15, 12, 0, 0, 0, time.UTC); !schedule.runs[0].end.Equal(want) {
		t.Errorf("end = %v, want %v", schedule.runs[0].end.UTC(), want)
	}
}

func TestReadScheduleRefusesInvalidRuns(t *testing.T) {
	invalidRuns := map[string]string{
		"two runs named r001": `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
  - {name: r001, start: 2026-12-15 14:00, end: 2026-12-15 15:00}`,
		"a run that ends at its start": `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 12:00}`,
		"a run that ends before its start": `
  - {name: r001, start: 2026-12-15 13:00, end: 2026-12-15 12:00}`,
		"two overlapping runs": `
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
  - {name: r002, start: 2026-12-15 12:30, end: 2026-12-15 13:30}`,
	}
	for description, runs := range invalidRuns {
		if _, err := readSchedule([]byte("campaign: pilot\nruns:" + runs + "\n")); err == nil {
			t.Errorf("a campaign with %s was accepted", description)
		}
	}
}

func TestExampleCampaignIsAValidSchedule(t *testing.T) {
	content, err := os.ReadFile("../experiments/example.yaml")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := readSchedule(content); err != nil {
		t.Errorf("experiments/example.yaml: %v", err)
	}
}

func TestReadScheduleRefusesRunsWithoutTimeToFinishAndPrepare(t *testing.T) {
	_, err := readSchedule([]byte(`campaign: pilot
runs:
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
  - {name: r002, start: 2026-12-15 13:05, end: 2026-12-15 14:00}
`))
	if err == nil {
		t.Errorf("a run that starts 5 minutes after the previous run ends was accepted, want at least %v between runs", runTurnaround)
	}
	if _, err := readSchedule([]byte(`campaign: pilot
runs:
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
  - {name: r002, start: 2026-12-15 13:15, end: 2026-12-15 14:00}
`)); err != nil {
		t.Errorf("a run that starts 15 minutes after the previous run ends was refused: %v", err)
	}
}

func TestReadScheduleOrdersRunsByStart(t *testing.T) {
	schedule, err := readSchedule([]byte(`campaign: pilot
runs:
  - {name: r002, start: 2026-12-15 14:00, end: 2026-12-15 15:00}
  - {name: r001, start: 2026-12-15 12:00, end: 2026-12-15 13:00}
`))
	if err != nil {
		t.Fatal(err)
	}
	if len(schedule.runs) != 2 || schedule.runs[0].name != "r001" || schedule.runs[1].name != "r002" {
		t.Errorf("runs = %+v, want r001 before r002", schedule.runs)
	}
}
