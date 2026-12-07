# Soak run, 4 to 7 December 2026

![CPU use and memory per component on the routers](footprint.png)

- **CPU use** is in percent of one of the router's four cores.
- **Memory** of a component is its resident set size, which counts a page shared between processes once for each process. Memory of the whole router is `MemTotal` minus `MemAvailable`.
- **Whole router** uses 21.0 % of one core and 458 MiB at the median. It covers the kernel and every process, so it is more than the sum of the bars.
- **Process collection script** covers the script's shell only, not the `ping` and `curl` processes it starts.

![Whole router CPU use, memory and EdgeCore log size over the run](router.png)

![Ping round-trip time, request time to web, Wi-Fi signal and receive bitrate over the run](network.png)
