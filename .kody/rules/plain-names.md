---
title: "Use short, plain names for functions, variables and tests"
scope: "file"
path: ["**/*.go", "**/*.sql", "**/*.sh", "ansible/files/**"]
severity_min: "medium"
---

## Instructions

Flag any new or renamed identifier that a reader cannot understand at a glance.

- A function name says what it returns or does, in the words the code already uses, such as `maxErrorInWindow` or `readTrackingLog`.
- A test name names the function or behaviour under test, such as `TestMaxErrorInWindow` or `TestAfterWrongSource`. Put the cases in a table or in `t.Run` names, not in the test function name.
- Flag a name longer than about five words, or one that reads as a sentence.
- Flag vague names such as `data`, `info`, `handle`, `process`, `helper`, `util` or `doStuff`.
- Flag names that do not match what the code does, and names that differ from the surrounding code's terms for the same thing.
- Flag abbreviations that are not standard in Go or in the domain.

Suggest a concrete shorter name in the comment.

### Bad example

```go
func largestLoggedMaxErrorAcrossTheWholeRunWindow(log string, from, to time.Time) float64

func TestTrackingRowsJustOutsideTheRunWidenTheBoundWithoutRejectingIt(t *testing.T)

func handleData(d string) error
```

### Good example

```go
func maxErrorInWindow(log string, from, to time.Time) float64

func TestMaxErrorInWindow(t *testing.T) {
	tests := []struct {
		name string
		...
	}{
		{name: "row in margin widens bound", ...},
	}
}

func parseClock(output string) error
```
