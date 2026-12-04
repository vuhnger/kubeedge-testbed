# Idle footprint, 4 December 2026

![CPU use and memory per component on the three routers](footprint.png)

Resource use on the three routers while `web` serves no load and the cloud node is connected. Each bar is the median of the samples taken every 5 s from 14:55 to 15:11 UTC, and the line spans the 5th to the 95th percentile. Each router gave 181 samples, and 152 for the containerd shims and the node exporter, which the logger picked up later.

- **CPU use** is in percent of one of the router's four cores.
- **Memory** of a component is its resident set size, which counts a page shared between processes once for each process. Memory of the whole router is `MemTotal` minus `MemAvailable`.
- **Whole router** covers the kernel and every process, so it is more than the sum of the rows below it.
- **Soak logger** covers the logger's shell only, not the `ping` and `curl` processes it starts.

This is pilot data from the soak log, not a measured run from the experiment design. `footprint.csv` holds the percentiles behind the figure.
