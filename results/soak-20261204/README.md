# Idle footprint, 4 December 2026

![CPU use and memory per component on the routers](footprint.png)

Resource use of each component on the routers while `web` serves no load and the cloud node is connected. Each bar is the median of the samples taken every 5 s on the three routers from 14:55 to 15:40 UTC, and the line spans the 5th to the 95th percentile. Each component has 1503 to 1506 samples, and 1419 for the containerd shims and the node exporter, which the script picked up later. The colours are those of the thesis diagrams.

- **CPU use** is in percent of one of the router's four cores.
- **Memory** of a component is its resident set size, which counts a page shared between processes once for each process. Memory of the whole router is `MemTotal` minus `MemAvailable`.
- **Whole router** uses 17.2 % of one core and 400 MiB. It covers the kernel and every process, so it is more than the sum of the bars.
- **Process collection script** covers the script's shell only, not the `ping` and `curl` processes it starts.

This is pilot data from the soak log, not a measured run from the experiment design. `footprint.csv` holds the percentiles behind the figure, for each router and for the three together. `../footprint.ipynb` draws the figure.
