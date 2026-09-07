package main

import "time"

type Clock struct {
	Now    func() time.Time
	Since  func(time.Time) time.Duration
	Origin time.Time
}

func SystemClock() Clock {
	return Clock{Now: time.Now, Since: time.Since, Origin: time.Now()}
}

func (clock Clock) MonotonicMillis() int64 {
	return clock.Since(clock.Origin).Milliseconds()
}

func millisecondsOf(duration time.Duration) float64 {
	return float64(duration.Nanoseconds()) / float64(time.Millisecond)
}
