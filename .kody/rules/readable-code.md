---
title: "Keep code easy to read"
scope: "file"
path: ["**/*.go", "**/*.sql", "**/*.sh", "ansible/files/**"]
severity_min: "medium"
---

## Instructions

Flag changed code that a reader has to read twice to follow.

- Nesting deeper than three levels where an early return or `continue` would flatten it.
- Functions longer than about 50 lines, or doing several unrelated things.
- Long boolean conditions without a named variable or helper.
- Clever one-liners, chained ternaries or dense expressions where plain statements would do.
- Comments that explain what the next line does instead of why. Code should read without them.
- Defensive checks or fallbacks that repeat a guarantee the code already has at that point. Do not flag cancellation, deadline or state guards, such as a check after a `select`.
- Error wrapping that adds no context.
- Two copies of the same logic, or an abstraction with a single caller.
- Dead code or parameters the change made unused.

Suggest the simpler version in the comment.

### Bad example

```go
func check(rows []row, from, to time.Time) error {
	for _, r := range rows {
		if !r.at.Before(from) {
			if !r.at.After(to) {
				if r.leap == "?" {
					// return an error because chrony is not synchronised
					return fmt.Errorf("not synchronised")
				}
			}
		}
	}
	return nil
}
```

### Good example

```go
func check(rows []row, from, to time.Time) error {
	for _, r := range rows {
		if r.at.Before(from) || r.at.After(to) {
			continue
		}
		if r.leap == "?" {
			return fmt.Errorf("chrony not synchronised at %s", r.at)
		}
	}
	return nil
}
```
