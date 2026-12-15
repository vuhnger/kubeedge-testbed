# Soak run, 4 to 7 December 2026

![CPU use and memory per component on the routers, both runs](../comparison/footprint.png)

- **CPU use** is in percent of one of the router's four cores.
- **Memory** of a component is its resident set size, which counts a page shared between processes once for each process. Memory of the whole router is `MemTotal` minus `MemAvailable`.
- **Whole router** uses 21.0 % of one core and 458 MiB at the median. It covers the kernel and every process, so it is more than the sum of the bars.
- **Process collection script** covers the script's shell only, not the `ping` and `curl` processes it starts.

![Labelled events, whole router CPU use, memory, EdgeCore log size, ping round-trip time, request time to web and Wi-Fi signal over both runs](../comparison/over-time.png)
