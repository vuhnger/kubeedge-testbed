# kubeedge-testbed

One cloud node and three edge nodes that run KubeEdge and EdgeMesh. The cloud node is a Debian VM on the Mac. The edge nodes are APU2 routers with the router image. `docs/setup.md` describes how to set the testbed up in the lab.

Run every command from the root of the repo.

## SSH

The VM forwards its SSH port to port 2200 on the Mac. The Mac has no address on the testbed network, so SSH to a router jumps through the cloud node. All four nodes accept the keys in `router/files/etc/dropbear/authorized_keys`.

| Node | Machine | Address | Command |
| --- | --- | --- | --- |
| `cloud` | VM on the Mac | 10.10.0.10 | `ssh -p 2200 root@127.0.0.1` |
| `edge-1` | `replicator02` | 10.10.0.11 | `ssh -J root@127.0.0.1:2200 root@10.10.0.11` |
| `edge-2` | `replicator04` | 10.10.0.12 | `ssh -J root@127.0.0.1:2200 root@10.10.0.12` |
| `edge-3` | `replicator05` | 10.10.0.13 | `ssh -J root@127.0.0.1:2200 root@10.10.0.13` |

A command after the address runs on that node. `kubectl` runs on the cloud node, and EdgeCore writes its log to `/root/measure/edgecore.log` on the disk of each router.

```sh
ssh -p 2200 root@127.0.0.1 kubectl get nodes
ssh -p 2200 root@127.0.0.1 kubectl get pods --all-namespaces --output wide
ssh -J root@127.0.0.1:2200 root@10.10.0.11 tail /root/measure/edgecore.log
```

## Cloud node

`cloud/boot-vm.sh en7` starts the VM with the cluster as it was and bridges it to the Mac's Ethernet adapter `en7`. `networksetup -listallhardwareports` shows the adapter's interface name. The command asks for the Mac password, because bridging needs root. Without an interface name, the VM starts with no link to the routers.

```sh
cloud/boot-vm.sh en7
ssh -p 2200 root@127.0.0.1 poweroff
```

The scripts under `cloud/` run on the cloud node from a copy of the repo. This command copies the files of the last commit, so run it again after each commit.

```sh
git archive HEAD | ssh -p 2200 root@127.0.0.1 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
```

## Rollout

`cloud/rollout` deletes `web` and creates it again from the image `web:v1`, as a Deployment or as a DaemonSet. It then updates `web` to `web:v2`. After each of the two steps it prints the image and the readiness of the `web` Pod on each node.

```sh
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/rollout deployment
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/rollout daemonset
```

## Measurement

A collector on each router reads CPU, memory, disk and storage counters every 5 s, for the whole router and for each `edgecore`, `edgemesh-agent`, `containerd` and `containerd-shim` process. It writes one JSON line per reading to `/root/measure` on the router's disk and sends nothing over the network. A log in RAM would add to the memory use that the collector reads for as long as a run lasts. `collector/` holds the collector, and `controller/` holds the commands that install, start and stop it from the cloud node.

The controller reaches the routers over SSH with the Mac's key. Add the key to the SSH agent and forward the agent with `-A`.

```sh
ssh-add
ssh -A -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/controller install
```

`install` builds the collector and copies it to each router with its init script. It also stops the soak logger of earlier commits on a router that still runs it. Run it again after a change to `collector/`.

```sh
ssh -A -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/controller start pilot r001
ssh -A -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/controller finish pilot r001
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
ssh -p 2200 root@127.0.0.1 "duckdb -readonly measure/pilot.duckdb \"SELECT node, process.name, max(process.rss_kb) / 1024 AS rss_mib FROM collector, unnest(proc) AS t(process) WHERE run = 'r001' GROUP BY ALL ORDER BY ALL\""
```

The notebook `results/footprint.ipynb` draws the run of 4 to 7 December from `soak.db`, the database of the soak logger that the collector replaced. It draws the CPU use and memory of each component, and the whole router, link, service and Wi-Fi logs over time. It writes the figures as PDF and PNG, with their tables, to the folder that `OUT_DIR` names. It needs `pandas` and `matplotlib`. Open it in Jupyter and choose Run All Cells in the Run menu.

```sh
jupyter lab results/footprint.ipynb
```

This command runs the notebook from the shell.

```sh
jupyter nbconvert --to notebook --execute --inplace results/footprint.ipynb
```

## Dashboard

```sh
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/dashboard up
```

Grafana then shows CPU, memory, network and disk for the four nodes at http://localhost:3300. The first `up` downloads three images, so run it once before the lab. Every node runs a node exporter, and Prometheus on the cloud node reads each one every 5 s over the testbed link. Take the dashboard down before a measured run, because that traffic and the exporter add to what the run measures.

```sh
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/dashboard down
```
