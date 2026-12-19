package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

const (
	answerBodyLimit    = 4096
	maxInFlight        = 2*time.Second/(100*time.Millisecond) + 1
	pendingRecordLimit = 600
	logDrainLimit      = 5 * time.Second
)

type requestRecord struct {
	Client    string  `json:"client"`
	Seq       int64   `json:"seq"`
	MonoMs    int64   `json:"mono_ms"`
	Sent      string  `json:"sent"`
	Outcome   string  `json:"outcome"`
	LagMs     float64 `json:"lag_ms"`
	LatencyMs float64 `json:"latency_ms"`
	Version   *string `json:"version"`
	Node      *string `json:"node"`
	Error     *string `json:"error"`
}

type missedSlot struct {
	Client  string    `json:"client"`
	Seq     int64     `json:"seq"`
	MonoMs  int64     `json:"mono_ms"`
	Due     time.Time `json:"due"`
	Outcome string    `json:"outcome"`
}

type finalRecord struct {
	Missed    int64  `json:"missed"`
	Client    string `json:"client"`
	Final     bool   `json:"final"`
	Slots     int64  `json:"slots"`
	Completed int64  `json:"completed"`
	Dropped   int64  `json:"dropped"`
}

type deadlineKey struct{}

type webAnswer struct {
	Version string `json:"version"`
	Node    string `json:"node"`
}

type probe struct {
	client             string
	url                string
	deadline           time.Duration
	http               *http.Client
	dial               func(context.Context, string, string) (net.Conn, error)
	log                io.Writer
	pendingRecordLimit int
	logDrainLimit      time.Duration
}

func newProbe(client, url string, deadline time.Duration, log io.Writer) *probe {
	p := &probe{
		client:             client,
		url:                url,
		deadline:           deadline,
		dial:               (&net.Dialer{}).DialContext,
		log:                log,
		pendingRecordLimit: pendingRecordLimit,
		logDrainLimit:      logDrainLimit,
	}
	p.http = &http.Client{
		Transport: &http.Transport{
			DisableKeepAlives: true,
			DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
				deadline, ok := ctx.Value(deadlineKey{}).(time.Time)
				if !ok {
					return nil, errors.New("dial without a request deadline")
				}
				ctx, cancel := context.WithDeadline(ctx, deadline)
				defer cancel()
				return p.dial(ctx, network, address)
			},
		},
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	return p
}

func (p *probe) send(seq int64, due, origin time.Time) requestRecord {
	start := time.Now()
	record := requestRecord{
		Client: p.client,
		Seq:    seq,
		MonoMs: start.Sub(origin).Milliseconds(),
		Sent:   start.UTC().Format("2006-01-02T15:04:05.000Z"),
		LagMs:  milliseconds(start.Sub(due)),
	}
	deadline := start.Add(p.deadline)
	ctx, cancel := context.WithDeadline(context.WithValue(context.Background(), deadlineKey{}, deadline), deadline)
	defer cancel()
	var connected atomic.Bool
	ctx = httptrace.WithClientTrace(ctx, &httptrace.ClientTrace{
		ConnectDone: func(_, _ string, err error) {
			if err == nil {
				connected.Store(true)
			}
		},
	})

	answer, err := p.request(ctx)
	record.LatencyMs = milliseconds(time.Since(start))
	switch {
	case err == nil:
		record.Outcome = "answer"
		record.Version = &answer.Version
		record.Node = &answer.Node
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		record.Outcome = "timeout"
		record.Error = errorText(err)
	case !connected.Load():
		record.Outcome = "refused"
		record.Error = errorText(err)
	default:
		record.Outcome = "reset"
		record.Error = errorText(err)
	}
	return record
}

func (p *probe) request(ctx context.Context) (webAnswer, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, p.url, nil)
	if err != nil {
		return webAnswer{}, err
	}
	response, err := p.http.Do(request)
	if err != nil {
		return webAnswer{}, err
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, answerBodyLimit+1))
	err = errors.Join(err, response.Body.Close())
	if err != nil {
		return webAnswer{}, err
	}
	if len(body) > answerBodyLimit {
		return webAnswer{}, fmt.Errorf("answer longer than %d bytes", answerBodyLimit)
	}
	if response.StatusCode != http.StatusOK {
		return webAnswer{}, fmt.Errorf("http %d", response.StatusCode)
	}
	var answer webAnswer
	if err := json.Unmarshal(body, &answer); err != nil {
		return webAnswer{}, err
	}
	if answer.Version != "v1" && answer.Version != "v2" {
		return webAnswer{}, fmt.Errorf("invalid version %q", answer.Version)
	}
	if answer.Node == "" {
		return webAnswer{}, errors.New("missing node")
	}
	return answer, nil
}

func errorText(err error) *string {
	var requestErr *url.Error
	if errors.As(err, &requestErr) {
		err = requestErr.Err
	}
	text := err.Error()
	return &text
}

func milliseconds(duration time.Duration) float64 {
	return float64(duration.Microseconds()/100) / 10
}

func (p *probe) run(ctx context.Context, interval time.Duration) error {
	return p.runSlots(ctx, interval, sleepUntil)
}

func (p *probe) runSlots(ctx context.Context, interval time.Duration, next func(context.Context, time.Time) bool) error {
	ctx, stopSending := context.WithCancel(ctx)
	defer stopSending()
	log := startRequestLog(p.log, p.pendingRecordLimit, time.Second, stopSending)
	var requests sync.WaitGroup
	inFlight := make(chan struct{}, maxInFlight)
	var completed atomic.Int64
	start := time.Now()
	var slots, missed int64
	for {
		due := start.Add(time.Duration(slots) * interval)
		if !next(ctx, due) {
			break
		}
		if !reserveRequest(ctx, inFlight, due.Add(interval)) {
			if ctx.Err() != nil {
				break
			}
			missed++
			now := time.Now()
			log.write(missedSlot{Client: p.client, Seq: slots, MonoMs: due.Sub(start).Milliseconds(), Due: now.Add(due.Sub(now)).UTC(), Outcome: "dropped"})
			slots++
			continue
		}
		requests.Add(1)
		go func(seq int64) {
			defer requests.Done()
			record := p.send(seq, due, start)
			<-inFlight
			log.write(record)
			completed.Add(1)
		}(slots)
		slots++
	}
	requests.Wait()
	counts := finalRecord{Client: p.client, Final: true, Slots: slots, Completed: completed.Load(), Missed: missed, Dropped: log.dropped.Load()}
	return log.finish(counts, p.logDrainLimit)
}

func reserveRequest(ctx context.Context, inFlight chan struct{}, next time.Time) bool {
	until := time.Until(next)
	if until <= 0 || ctx.Err() != nil {
		return false
	}
	timer := time.NewTimer(until)
	defer timer.Stop()
	select {
	case inFlight <- struct{}{}:
		if ctx.Err() != nil || !time.Now().Before(next) {
			<-inFlight
			return false
		}
		return true
	case <-ctx.Done():
		return false
	case <-timer.C:
		return false
	}
}

func sleepUntil(ctx context.Context, due time.Time) bool {
	if ctx.Err() != nil {
		return false
	}
	timer := time.NewTimer(time.Until(due))
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}

type requestLog struct {
	records chan any
	dropped atomic.Int64
	failed  func()
	failure sync.Once
	err     error
	done    chan struct{}
}

func startRequestLog(destination io.Writer, pendingLimit int, flushPeriod time.Duration, failed func()) *requestLog {
	log := &requestLog{records: make(chan any, pendingLimit), failed: failed, done: make(chan struct{})}
	go log.writeUntilClosed(bufio.NewWriter(destination), flushPeriod)
	return log
}

func (l *requestLog) write(record any) {
	select {
	case l.records <- record:
	default:
		l.dropped.Add(1)
		l.fail(fmt.Errorf("the log fell %d records behind", cap(l.records)))
	}
}

func (l *requestLog) fail(err error) {
	l.failure.Do(func() {
		l.err = err
		l.failed()
	})
}

func (l *requestLog) writeUntilClosed(writer *bufio.Writer, flushPeriod time.Duration) {
	defer close(l.done)
	flushes := time.NewTicker(flushPeriod)
	defer flushes.Stop()
	for {
		select {
		case record, open := <-l.records:
			if !open {
				if err := writer.Flush(); err != nil {
					l.fail(err)
				}
				return
			}
			line, err := json.Marshal(record)
			if err != nil {
				panic(err)
			}
			if _, err := writer.Write(append(line, '\n')); err != nil {
				l.fail(err)
			}
		case <-flushes.C:
			if err := writer.Flush(); err != nil {
				l.fail(err)
			}
		}
	}
}

func (l *requestLog) finish(last any, limit time.Duration) error {
	deadline := time.After(limit)
	unfinished := fmt.Errorf("the log did not finish writing within %v", limit)
	select {
	case l.records <- last:
		close(l.records)
	case <-deadline:
		close(l.records)
		return unfinished
	}
	select {
	case <-l.done:
		return l.err
	case <-deadline:
		return unfinished
	}
}

func main() {
	client := flag.String("client", "", "client name written on every record, such as client-1")
	url := flag.String("url", "", "web URL to request")
	interval := flag.Duration("interval", 100*time.Millisecond, "time between scheduled requests")
	deadline := flag.Duration("deadline", 2*time.Second, "time limit of one request")
	logPath := flag.String("log", "", "file the records are appended to")
	flag.Parse()
	if *client == "" || *url == "" || *logPath == "" || *interval <= 0 || *deadline <= 0 {
		flag.Usage()
		os.Exit(2)
	}

	logFile, err := os.OpenFile(*logPath, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o644)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	err = newProbe(*client, *url, *deadline, logFile).run(ctx, *interval)
	if closeErr := logFile.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
