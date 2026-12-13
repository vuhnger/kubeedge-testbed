# kubeedge-testbed

One cloud node and three edge nodes that run KubeEdge and EdgeMesh. The cloud node is a Raspberry Pi 5. The edge nodes are APU2 routers with the router image. `docs/setup.md` describes how to set the testbed up in the lab.

Run every command from the root of the repo.

## SSH

The Mac reaches the cloud node over Tailscale from any network. The Mac has no address on the testbed network, so SSH to a router jumps through the cloud node. All four nodes accept the keys in `router/files/etc/dropbear/authorized_keys`.

| Node | Machine | Address | Command |
| --- | --- | --- | --- |
| `cloud` | Raspberry Pi 5 | 10.10.0.10 | `ssh root@100.75.126.113` |
| `edge-1` | `replicator02` | 10.10.0.11 | `ssh -J root@100.75.126.113 root@10.10.0.11` |
| `edge-2` | `replicator04` | 10.10.0.12 | `ssh -J root@100.75.126.113 root@10.10.0.12` |
| `edge-3` | `replicator05` | 10.10.0.13 | `ssh -J root@100.75.126.113 root@10.10.0.13` |

A command after the address runs on that node. `kubectl` runs on the cloud node, and EdgeCore writes its log to `/root/measure/edgecore.log` on the disk of each router.

```sh
ssh root@100.75.126.113 kubectl get nodes
ssh root@100.75.126.113 kubectl get pods --all-namespaces --output wide
ssh -J root@100.75.126.113 root@10.10.0.11 tail /root/measure/edgecore.log
```

## Cloud node

The Pi has the Tailscale address 100.75.126.113 and the address 192.168.1.10 on the access point's network. Its `eth0` keeps 10.10.0.10 without a cable, so k3s starts away from the access point too. The Ansible playbook `ansible/cloud.yaml` sets it up, and `ansible/edges.yaml` joins the routers. `docs/setup.md` describes both.

The scripts under `cloud/` run on the cloud node from a copy of the repo. This command copies the files of the last commit, so run it again after each commit.

```sh
git archive HEAD | ssh root@100.75.126.113 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
```

## Rollout

`cloud/rollout` deletes `web` and creates it again from the image `web:v1`, as a Deployment or as a DaemonSet. It then updates `web` to `web:v2`. After each of the two steps it prints the image and the readiness of the `web` Pod on each node.

```sh
ssh root@100.75.126.113 kubeedge-testbed/cloud/rollout deployment
ssh root@100.75.126.113 kubeedge-testbed/cloud/rollout daemonset
```

## Measurement

A collector on each router reads CPU, memory, disk and storage counters every 5 s, for the whole router and for each `edgecore`, `edgemesh-agent`, `containerd` and `containerd-shim` process. It writes one JSON line per reading to `/root/measure` on the router's disk and sends nothing over the network. A log in RAM would add to the memory use that the collector reads for as long as a run lasts. For the same reason, OpenWrt's `/tmp` and `/var` live in RAM, so containerd keeps its images in `/root/containerd`, EdgeCore keeps its pod files in `/root/kubelet` and the pod network keeps its addresses in `/root/cni` on the router's disk. When `edges.yaml` finds them still in RAM, it reboots the router so the old copies leave RAM, and waits for it to come back. The router then pulls its images from the cloud node's registry once, so run `edges.yaml` before a run starts, not during one. `collector/` holds the collector, and `controller/` holds the commands that install, start and stop it from the cloud node.

The controller reaches the routers over SSH with the Mac's key. Add the key to the SSH agent and forward the agent with `-A`.

```sh
ssh-add
ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller install
```

`install` builds the collector and copies it to each router with its init script. It also stops the soak logger of earlier commits on a router that still runs it. Run it again after a change to `collector/`.

```sh
ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller start pilot r001
ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller finish pilot r001
```

`start` takes a campaign and a run. It starts the collector on each router and notes the size of EdgeCore's log. It starts nothing while a router still holds the collector log of an earlier run. If one collector does not start, it stops the others again.

`finish` stops the collectors on all routers. It then copies each router's collector log, and the part of EdgeCore's log written since `start`, to `~/measure/<campaign>/<run>` on the cloud node. It checks the size and the checksum of each copy against the router and then deletes the collector log there. Last, it loads the collector logs into the DuckDB database `~/measure/<campaign>.duckdb` and prints the number of records per router. A campaign has one database, and loading a run again replaces its records.

The table `collector` has one row per reading. `controller/load.sql` sets the type of every column.

| Column | Content |
| --- | --- |
| `run`, `node`, `seq` | Run, router and number of the reading, counted from 0 |
| `ts`, `mono_ms` | Wall-clock time in UTC and milliseconds since the collector started, on the monotonic clock |
| `cpu` | Number of cores, jiffies per second and the cumulative counters of the `cpu` line in `/proc/stat` |
| `mem` | `MemTotal` and `MemAvailable` in kB |
| `proc` | One entry per process with its name, pid, start time, CPU time in jiffies and RSS in kB |
| `oom_kill` | Cumulative number of processes the kernel killed for lack of memory |
| `disk` | Cumulative 512-byte sectors read from and written to the whole disk |
| `fs` | Total and free bytes of the file system with containerd's data and of the one with `/root/measure` |
| `self` | CPU time and RSS of the collector |

```sh
ssh root@100.75.126.113 "duckdb -readonly measure/pilot.duckdb \"SELECT node, process.name, max(process.rss_kb) / 1024 AS rss_mib FROM collector, unnest(proc) AS t(process) WHERE run = 'r001' GROUP BY ALL ORDER BY ALL\""
```

The notebook `results/footprint.ipynb` compares the soak runs that `RUNS` names, from each run's `soak.db`, the database of the soak logger that the collector replaced. For each run it draws the CPU use and memory of each component, and the whole router, link, service and Wi-Fi logs over time, into the run's folder. It shades the events of the run's `events.csv`. Into `results/comparison` it draws the runs side by side, with a table of their medians and one of pings, requests and Wi-Fi per router. It also draws whole-router CPU and memory, ping and request times and Wi-Fi signal of both runs over the hours since each started, and writes how many MiB of memory each router gained per day. The notebook reads each run from `soak.db` in the run's folder under `~/.local/share/kubeedge-testbed`, which `DATA_DIR` names. To make one, run `results/collect-soak.sh <run folder>` after the run has ended. It copies `/root/soak`, the part of the EdgeCore log written during the run, the pod logs, `logread` and the hardware of each router over the cloud node into `edge-1`, `edge-2` and `edge-3` of the run's folder, and stops if a router is still logging. The VPS and the cloud node can log in to the routers, so it runs from the VPS too. Then import them. For the run that ends 14 December:

```sh
results/import-soak.sh ~/.local/share/kubeedge-testbed/soak-20261214
``` It needs `pandas` and `matplotlib`. Open it in Jupyter and choose Run All Cells in the Run menu.

```sh
jupyter lab results/footprint.ipynb
```

This command runs the notebook from the shell.

```sh
jupyter nbconvert --to notebook --execute --inplace results/footprint.ipynb
```

## Dashboard

```sh
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard up
```

Grafana then shows CPU, memory, network, disk, temperature, load, undervoltage and uptime for the cloud node at http://100.75.126.113:3000. Prometheus reads the node exporter on the cloud node every 5 s, keeps 15 days, at most 1 GB, in `/var/lib/prometheus` and sends nothing over the testbed link, so the dashboard stays up during measured runs. The first `up` downloads three images over the access point's SIM.

`routers` puts a node exporter on each router as well and reads all four nodes. That traffic and the exporters add to what a run measures, so run `up` again before a measured run to go back to the cloud node alone. `down` removes the dashboard.

```sh
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard routers
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard up
```

## Health check

A timer on the VPS checks the cloud node over Tailscale every 5 minutes and posts to ntfy after two misses in a row, and again when it answers. The user `health` on the Pi accepts only the VPS's key in `ansible/files/health-check.pub`, and that key can run only `report-cloud-readiness`, which prints whether the node `cloud` is Ready. The VPS side lives in the infra repo.
