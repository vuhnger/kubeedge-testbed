package main

import (
	"context"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

const (
	serviceNamespace = "testbed-system"
	serviceName      = "echo"
	servicePort      = 5003
	clusterDomain    = "svc.cluster.local"
	dnsServer        = "169.254.96.16:53"

	probeSpoolDirectory = "/srv/testbed/probe"
	probeInterval       = 100 * time.Millisecond
	probeDeadline       = time.Second
	probeMaxInFlight    = 32
	requestPoll         = 2 * time.Second
	constantProfile     = "constant"

	echoListenAddress = ":5003"
	echoMaxConcurrent = 256

	stateSpoolPath      = "/srv/testbed/convergence.ndjson"
	procRoot            = "/host/proc"
	collectInterval     = 5 * time.Second
	collectSpoolPath    = "/srv/testbed/metrics.ndjson"
	tunnelPort          = 20006
	conntrackMaxEntries = 10000
	layerInterval       = time.Second
	dnsDeadline         = time.Second
	endpointsDeadline   = 3 * time.Second
	procDeadline        = time.Second
)

var conntrackPorts = []int{5001, 5002, 5003}

func main() {
	os.Exit(run(os.Args[1:]))
}

func run(arguments []string) int {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	commands := map[string]func(context.Context, *slog.Logger) error{
		"probe":   runProbeCommand,
		"echo":    runEchoCommand,
		"state":   runStateCommand,
		"collect": runCollectCommand,
	}
	usage := "usage: service-probe probe|echo|state|collect"

	if len(arguments) == 0 {
		logger.Error(usage)
		return 2
	}
	selected, known := commands[arguments[0]]
	if !known {
		logger.Error(usage, "unknown", arguments[0])
		return 2
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	if err := selected(ctx, logger); err != nil {
		logger.Error(arguments[0]+" stopped", "error", err)
		return 1
	}
	return 0
}

func runProbeCommand(ctx context.Context, logger *slog.Logger) error {
	env := &requiredEnvironment{}
	prober := Prober{
		Resolve:  ResolverAt(dnsServer).LookupHost,
		Target:   Target{Name: serviceHostName(), Port: servicePort, DNSServer: dnsServer},
		Deadline: probeDeadline,
		NodeName: env.value("NODE_NAME"),
	}
	if env.firstMissing != nil {
		return env.firstMissing
	}
	if err := ensureWritableDirectory(probeSpoolDirectory); err != nil {
		return err
	}

	logger.Info("probe ready", "node", prober.NodeName, "target", prober.Target, "spool", probeSpoolDirectory)

	return WatchForRequests(ctx, probeSpoolDirectory, requestPoll, logger, func(ctx context.Context, request RunRequest) error {
		if request.Profile != constantProfile {
			return fmt.Errorf("unknown profile %q, the only supported profile is %q", request.Profile, constantProfile)
		}
		spool, err := OpenSpool(filepath.Join(probeSpoolDirectory, request.RunID+".ndjson"))
		if err != nil {
			return err
		}
		defer func() { _ = spool.Close() }()

		runProber := prober
		runProber.RunID = request.RunID
		return RunProbe(ctx, runProber, spool, ProbeSchedule{Interval: probeInterval, MaxInFlight: probeMaxInFlight, Duration: request.Duration}, logger)
	})
}

func runEchoCommand(ctx context.Context, logger *slog.Logger) error {
	env := &requiredEnvironment{}
	identity := Identity{
		PodName:  env.value("POD_NAME"),
		PodIP:    env.value("POD_IP"),
		NodeName: env.value("NODE_NAME"),
	}
	if env.firstMissing != nil {
		return env.firstMissing
	}

	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp", echoListenAddress)
	if err != nil {
		return fmt.Errorf("listening on %s: %w", echoListenAddress, err)
	}

	logger.Info("echo ready", "identity", identity, "listen", listener.Addr().String())

	server := EchoServer{Identity: identity, MaxConcurrent: echoMaxConcurrent, Logger: logger}
	return server.Serve(ctx, listener)
}

func runStateCommand(ctx context.Context, logger *slog.Logger) error {
	env := &requiredEnvironment{}
	settings := StateSettings{
		NodeName: env.value("NODE_NAME"),
		Service:  ServiceView{Namespace: serviceNamespace, Name: serviceName, Port: servicePort},
		Logger:   logger,
	}
	if env.firstMissing != nil {
		return env.firstMissing
	}

	spool, err := OpenSpool(stateSpoolPath)
	if err != nil {
		return err
	}
	defer func() {
		if closeErr := spool.Close(); closeErr != nil {
			logger.Error("the spool did not close cleanly, samples may be missing", "error", closeErr)
		}
	}()

	schedules := []LayerSchedule{
		{Layer: DNSLayer{Resolve: ResolverAt(dnsServer).LookupHost, Host: serviceHostName()}, Deadline: dnsDeadline},
		{Layer: EndpointsLayer{BaseURL: "http://127.0.0.1:10550"}, Deadline: endpointsDeadline},
		{Layer: MeshLayer{ProcRoot: procRoot}, Deadline: procDeadline},
		{Layer: ConntrackLayer{ProcRoot: procRoot, MaxEntries: conntrackMaxEntries}, Deadline: procDeadline},
	}

	logger.Info("state sampler started", "node", settings.NodeName, "service", settings.Service, "spool", stateSpoolPath)

	RunState(ctx, schedules, settings, spool)
	logger.Info("state sampler shutting down")
	return nil
}

func runCollectCommand(ctx context.Context, logger *slog.Logger) error {
	env := &requiredEnvironment{}
	nodeName := env.value("NODE_NAME")
	if env.firstMissing != nil {
		return env.firstMissing
	}

	spool, err := OpenSpool(collectSpoolPath)
	if err != nil {
		return err
	}
	defer func() {
		if closeErr := spool.Close(); closeErr != nil {
			logger.Error("the spool did not close cleanly, samples may be missing", "error", closeErr)
		}
	}()

	logger.Info("collector started", "node", nodeName, "interval", collectInterval.String(), "spool", collectSpoolPath)

	collectUntilStopped(ctx, spool, nodeName, procRoot, filepath.Dir(collectSpoolPath), logger)
	return nil
}

func collectUntilStopped(ctx context.Context, spool *Spool, nodeName string, procRoot string, storagePath string, logger *slog.Logger) {
	ticker := time.NewTicker(collectInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			logger.Info("collector shutting down")
			return
		case now := <-ticker.C:
			sample, err := takeSample(procRoot, storagePath, nodeName, now)
			if err != nil {
				logger.Error("sampling failed", "error", err)
				continue
			}
			if err := spool.Append(sample); err != nil {
				logger.Error("writing sample failed", "error", err)
			}
		}
	}
}

func serviceHostName() string {
	return fmt.Sprintf("%s.%s.%s", serviceName, serviceNamespace, clusterDomain)
}

func ensureWritableDirectory(directory string) error {
	if err := os.MkdirAll(directory, 0o755); err != nil {
		return fmt.Errorf("creating %s: %w", directory, err)
	}
	checkPath := filepath.Join(directory, ".writable")
	if err := os.WriteFile(checkPath, []byte{}, 0o644); err != nil {
		return fmt.Errorf("%s is not writable: %w", directory, err)
	}
	return os.Remove(checkPath)
}

type requiredEnvironment struct {
	firstMissing error
}

func (env *requiredEnvironment) value(name string) string {
	value := os.Getenv(name)
	if value == "" && env.firstMissing == nil {
		env.firstMissing = fmt.Errorf("environment variable %s must be set", name)
	}
	return value
}
