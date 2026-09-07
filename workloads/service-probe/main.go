package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	commandProbe = "probe"
	commandEcho  = "echo"
	commandState = "state"

	defaultServiceNamespace = "testbed-system"
	defaultServiceName      = "echo"
	defaultServicePort      = 5003
	defaultClusterDomain    = "svc.cluster.local"
	defaultDNSServer        = "169.254.96.16:53"

	defaultProbeSpoolDirectory = "/srv/testbed/probe"
	defaultProbeInterval       = 100 * time.Millisecond
	defaultProbeDeadline       = time.Second
	defaultMaxInFlight         = 32
	defaultRequestPoll         = 2 * time.Second
	constantProfile            = "constant"

	defaultEchoListenAddress = ":5003"
	defaultEchoMaxConcurrent = 256
	defaultEchoReplyDeadline = 2 * time.Second

	defaultStateSpoolPath      = "/srv/testbed/convergence.ndjson"
	defaultProcRoot            = "/host/proc"
	defaultMetaServerURL       = "http://127.0.0.1:10550"
	defaultTunnelPort          = 20006
	defaultConntrackPorts      = "5001,5002,5003"
	defaultConntrackMaxEntries = 10000
	defaultLayerInterval       = time.Second
	defaultDNSDeadline         = time.Second
	defaultEndpointsDeadline   = 3 * time.Second
	defaultProcDeadline        = time.Second

	writabilityCheckFileName = ".writable"
)

func main() {
	os.Exit(run(os.Args[1:]))
}

type command func(ctx context.Context, arguments []string, logger *slog.Logger) error

func commandNamed(name string) (command, bool) {
	switch name {
	case commandProbe:
		return runProbeCommand, true
	case commandEcho:
		return runEchoCommand, true
	case commandState:
		return runStateCommand, true
	}
	return nil, false
}

func run(arguments []string) int {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	usage := fmt.Sprintf("usage: service-probe %s|%s|%s [flags]", commandProbe, commandEcho, commandState)

	if len(arguments) == 0 {
		logger.Error(usage)
		return 2
	}
	selected, known := commandNamed(arguments[0])
	if !known {
		logger.Error(usage, "unknown", arguments[0])
		return 2
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	if err := selected(ctx, arguments[1:], logger); err != nil {
		logger.Error(arguments[0]+" stopped", "error", err)
		return 1
	}
	return 0
}

func runProbeCommand(ctx context.Context, arguments []string, logger *slog.Logger) error {
	flags := flag.NewFlagSet(commandProbe, flag.ContinueOnError)
	spoolDirectory := flags.String("spool-dir", defaultProbeSpoolDirectory, "directory requests arrive in and per-run spools are written to")
	targetName := flags.String("target-name", defaultTargetName(), "service name to resolve, queried with a trailing dot")
	targetPort := flags.Int("target-port", defaultServicePort, "port the echo service listens on")
	dnsServer := flags.String("dns-server", defaultDNSServer, "dns server every lookup is sent to, ignoring resolv.conf")
	interval := flags.Duration("interval", defaultProbeInterval, "time between attempts")
	deadline := flags.Duration("deadline", defaultProbeDeadline, "deadline for one attempt across dns, connect and response")
	maxInFlight := flags.Int("max-in-flight", defaultMaxInFlight, "attempts allowed in flight before a tick is recorded as skipped")
	requestPoll := flags.Duration("request-poll", defaultRequestPoll, "time between looks for a request file")
	if err := flags.Parse(arguments); err != nil {
		return err
	}

	nodeName, err := requiredEnvironmentVariable("NODE_NAME")
	if err != nil {
		return err
	}
	podName, err := requiredEnvironmentVariable("POD_NAME")
	if err != nil {
		return err
	}
	if err := ensureWritableDirectory(*spoolDirectory); err != nil {
		return err
	}

	dialer := &net.Dialer{}
	prober := Prober{
		Resolve:  ResolverAt(*dnsServer, dialer).LookupHost,
		Dial:     dialer.DialContext,
		Clock:    SystemClock(),
		Target:   Target{Name: *targetName, Port: *targetPort, DNSServer: *dnsServer},
		Deadline: *deadline,
		NodeName: nodeName,
		PodName:  podName,
	}
	schedule := ProbeSchedule{Interval: *interval, MaxInFlight: *maxInFlight}

	logger.Info("probe ready", "node", nodeName, "pod", podName, "target", prober.Target, "spool", *spoolDirectory)

	return WatchForRequests(ctx, *spoolDirectory, *requestPoll, logger, func(ctx context.Context, request RunRequest) error {
		if request.Profile != constantProfile {
			return fmt.Errorf("unknown profile %q, the only supported profile is %q", request.Profile, constantProfile)
		}
		spool, err := OpenSpool(filepath.Join(*spoolDirectory, request.RunID+".ndjson"))
		if err != nil {
			return err
		}
		defer func() { _ = spool.Close() }()

		runProber := prober
		runProber.RunID = request.RunID
		runSchedule := schedule
		runSchedule.Duration = request.Duration
		return RunProbe(ctx, runProber, spool, runSchedule, logger)
	})
}

func runEchoCommand(ctx context.Context, arguments []string, logger *slog.Logger) error {
	flags := flag.NewFlagSet(commandEcho, flag.ContinueOnError)
	listenAddress := flags.String("listen", defaultEchoListenAddress, "address to accept echo requests on")
	maxConcurrent := flags.Int("max-concurrent", defaultEchoMaxConcurrent, "connections answered at once, the rest are accepted and closed")
	replyDeadline := flags.Duration("reply-deadline", defaultEchoReplyDeadline, "time one connection may take to send its request and take the reply")
	if err := flags.Parse(arguments); err != nil {
		return err
	}

	identity, err := identityFromEnvironment()
	if err != nil {
		return err
	}

	listener, err := (&net.ListenConfig{}).Listen(ctx, transportTCP, *listenAddress)
	if err != nil {
		return fmt.Errorf("listening on %s: %w", *listenAddress, err)
	}

	logger.Info("echo ready", "identity", identity, "listen", listener.Addr().String())

	server := EchoServer{
		Identity:      identity,
		Clock:         SystemClock(),
		MaxConcurrent: *maxConcurrent,
		ReplyDeadline: *replyDeadline,
		Logger:        logger,
	}
	return server.Serve(ctx, listener)
}

func runStateCommand(ctx context.Context, arguments []string, logger *slog.Logger) error {
	flags := flag.NewFlagSet(commandState, flag.ContinueOnError)
	spoolPath := flags.String("spool-path", defaultStateSpoolPath, "append-only file state samples are written to")
	procRoot := flags.String("proc-root", defaultProcRoot, "path the host procfs is mounted at")
	dnsServer := flags.String("dns-server", defaultDNSServer, "dns server every lookup is sent to, ignoring resolv.conf")
	metaServerURL := flags.String("metaserver-url", defaultMetaServerURL, "base url of the edgecore metaserver")
	serviceNamespace := flags.String("service-namespace", defaultServiceNamespace, "namespace of the service under observation")
	serviceName := flags.String("service-name", defaultServiceName, "name of the service under observation")
	servicePort := flags.Int("service-port", defaultServicePort, "port of the service under observation")
	tunnelPort := flags.Int("tunnel-port", defaultTunnelPort, "edgemesh tunnel port sockets are kept for")
	conntrackPorts := flags.String("conntrack-ports", defaultConntrackPorts, "comma separated destination ports conntrack entries are kept for")
	conntrackMaxEntries := flags.Int("conntrack-max-entries", defaultConntrackMaxEntries, "conntrack entries kept per sample before the sample is marked truncated")
	dnsInterval := flags.Duration("dns-interval", defaultLayerInterval, "time between dns samples")
	endpointsInterval := flags.Duration("endpoints-interval", defaultLayerInterval, "time between endpoints samples")
	meshInterval := flags.Duration("mesh-interval", defaultLayerInterval, "time between mesh samples")
	conntrackInterval := flags.Duration("conntrack-interval", defaultLayerInterval, "time between conntrack samples")
	dnsDeadline := flags.Duration("dns-deadline", defaultDNSDeadline, "deadline for one dns sample")
	endpointsDeadline := flags.Duration("endpoints-deadline", defaultEndpointsDeadline, "deadline for one metaserver request")
	if err := flags.Parse(arguments); err != nil {
		return err
	}

	nodeName, err := requiredEnvironmentVariable("NODE_NAME")
	if err != nil {
		return err
	}
	environment, err := requiredEnvironmentVariable("TESTBED_ENVIRONMENT")
	if err != nil {
		return err
	}
	watchedPorts, err := parsePortList(*conntrackPorts)
	if err != nil {
		return err
	}

	spool, err := OpenSpool(*spoolPath)
	if err != nil {
		return err
	}
	defer func() {
		if closeErr := spool.Close(); closeErr != nil {
			logger.Error("the spool did not close cleanly, samples may be missing", "error", closeErr)
		}
	}()

	service := ServiceView{Namespace: *serviceNamespace, Name: *serviceName, Port: *servicePort}
	dialer := &net.Dialer{}
	schedules := []LayerSchedule{
		{
			Layer:    DNSLayer{Resolve: ResolverAt(*dnsServer, dialer).LookupHost, Host: serviceHostName(service)},
			Interval: *dnsInterval,
			Deadline: *dnsDeadline,
		},
		{
			Layer: EndpointsLayer{
				Client:    &http.Client{Timeout: *endpointsDeadline},
				BaseURL:   *metaServerURL,
				Namespace: service.Namespace,
				Service:   service.Name,
			},
			Interval: *endpointsInterval,
			Deadline: *endpointsDeadline,
		},
		{
			Layer:    MeshLayer{ProcRoot: *procRoot, TunnelPort: *tunnelPort},
			Interval: *meshInterval,
			Deadline: defaultProcDeadline,
		},
		{
			Layer:    ConntrackLayer{ProcRoot: *procRoot, ServicePorts: watchedPorts, MaxEntries: *conntrackMaxEntries},
			Interval: *conntrackInterval,
			Deadline: defaultProcDeadline,
		},
	}

	logger.Info("state sampler started", "node", nodeName, "environment", environment, "service", service, "spool", *spoolPath)

	RunState(ctx, schedules, StateSettings{
		NodeName:    nodeName,
		Environment: environment,
		Service:     service,
		Clock:       SystemClock(),
		Logger:      logger,
	}, spool)
	logger.Info("state sampler shutting down")
	return nil
}

func defaultTargetName() string {
	return serviceHostName(ServiceView{Namespace: defaultServiceNamespace, Name: defaultServiceName})
}

func serviceHostName(service ServiceView) string {
	return fmt.Sprintf("%s.%s.%s", service.Name, service.Namespace, defaultClusterDomain)
}

func identityFromEnvironment() (Identity, error) {
	podName, err := requiredEnvironmentVariable("POD_NAME")
	if err != nil {
		return Identity{}, err
	}
	podIP, err := requiredEnvironmentVariable("POD_IP")
	if err != nil {
		return Identity{}, err
	}
	nodeName, err := requiredEnvironmentVariable("NODE_NAME")
	if err != nil {
		return Identity{}, err
	}
	return Identity{PodName: podName, PodIP: podIP, NodeName: nodeName}, nil
}

func parsePortList(list string) ([]int, error) {
	if strings.TrimSpace(list) == "" {
		return nil, errors.New("the port list is empty, so every conntrack entry would be dropped")
	}
	fields := strings.Split(list, ",")
	ports := make([]int, 0, len(fields))
	for _, field := range fields {
		port, err := strconv.Atoi(strings.TrimSpace(field))
		if err != nil {
			return nil, fmt.Errorf("port %q: %w", field, err)
		}
		ports = append(ports, port)
	}
	return ports, nil
}

func ensureWritableDirectory(directory string) error {
	if err := os.MkdirAll(directory, 0o755); err != nil {
		return fmt.Errorf("creating %s: %w", directory, err)
	}
	checkPath := filepath.Join(directory, writabilityCheckFileName)
	if err := os.WriteFile(checkPath, []byte{}, 0o644); err != nil {
		return fmt.Errorf("%s is not writable: %w", directory, err)
	}
	return os.Remove(checkPath)
}

func requiredEnvironmentVariable(name string) (string, error) {
	value := os.Getenv(name)
	if value == "" {
		return "", fmt.Errorf("environment variable %s must be set", name)
	}
	return value, nil
}
