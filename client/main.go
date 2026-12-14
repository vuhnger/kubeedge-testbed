package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/http/httptrace"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

const answerBodyLimit = 4096

type requestRecord struct {
	Client    string  `json:"client"`
	Seq       int64   `json:"seq"`
	Sent      string  `json:"sent"`
	Outcome   string  `json:"outcome"`
	LagMs     float64 `json:"lag_ms"`
	LatencyMs float64 `json:"latency_ms"`
	Version   *string `json:"version"`
	Node      *string `json:"node"`
	Error     *string `json:"error"`
}

type finalRecord struct {
	Client    string `json:"client"`
	Final     bool   `json:"final"`
	Slots     int64  `json:"slots"`
	Completed int64  `json:"completed"`
}

type webAnswer struct {
	Version string `json:"version"`
	Node    string `json:"node"`
}

type probe struct {
	client   string
	url      string
	deadline time.Duration
	http     *http.Client
	log      io.Writer
}

func newProbe(client, url string, deadline time.Duration, log io.Writer) *probe {
	return &probe{
		client:   client,
		url:      url,
		deadline: deadline,
		http: &http.Client{
			Transport: &http.Transport{DisableKeepAlives: true},
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
		log: log,
	}
}

func (p *probe) send(seq int64, due time.Time) requestRecord {
	start := time.Now()
	record := requestRecord{
		Client: p.client,
		Seq:    seq,
		Sent:   start.UTC().Format("2006-01-02T15:04:05.000Z"),
		LagMs:  milliseconds(start.Sub(due)),
	}
	ctx, cancel := context.WithTimeout(context.Background(), p.deadline)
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
	defer response.Body.Close()
	body, err := io.ReadAll(io.LimitReader(response.Body, answerBodyLimit))
	if err != nil {
		return webAnswer{}, err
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
	text := err.Error()
	return &text
}

func milliseconds(duration time.Duration) float64 {
	return float64(duration.Microseconds()/100) / 10
}

func (p *probe) run(ctx context.Context, interval time.Duration) error {
	log := &requestLog{writer: bufio.NewWriter(p.log)}
	stopFlushing := log.flushEvery(time.Second)
	var requests sync.WaitGroup
	var completed atomic.Int64
	start := time.Now()
	var slots int64
	for {
		due := start.Add(time.Duration(slots) * interval)
		if !sleepUntil(ctx, due) {
			break
		}
		requests.Add(1)
		go func(seq int64) {
			defer requests.Done()
			log.write(p.send(seq, due))
			completed.Add(1)
		}(slots)
		slots++
	}
	requests.Wait()
	stopFlushing()
	log.write(finalRecord{Client: p.client, Final: true, Slots: slots, Completed: completed.Load()})
	return log.flush()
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
	mutex  sync.Mutex
	writer *bufio.Writer
}

func (l *requestLog) write(record any) {
	line, err := json.Marshal(record)
	if err != nil {
		panic(err)
	}
	l.mutex.Lock()
	defer l.mutex.Unlock()
	_, _ = l.writer.Write(append(line, '\n'))
}

func (l *requestLog) flush() error {
	l.mutex.Lock()
	defer l.mutex.Unlock()
	return l.writer.Flush()
}

func (l *requestLog) flushEvery(period time.Duration) (stop func()) {
	ticker := time.NewTicker(period)
	stopping := make(chan struct{})
	stopped := make(chan struct{})
	go func() {
		defer close(stopped)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				_ = l.flush()
			case <-stopping:
				return
			}
		}
	}()
	return func() {
		close(stopping)
		<-stopped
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
