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

## Soak log

`router/soak/start.sh` starts a logger on each router that runs until the end time, with or without the cloud node. The logger writes to `/root/soak` on the router's disk and starts again after a power cycle.

```sh
router/soak/start.sh 2026-12-14T06:00:00Z
```

| File | Interval | Content |
| --- | --- | --- |
| `link.csv` | 1 s | Round-trip time of one ping to each of the other two routers, empty when the reply is lost |
| `node.csv` | 5 s | CPU counters from `/proc/stat` and memory fields from `/proc/meminfo`, among them `MemTotal`, `MemAvailable`, `Shmem` for files in RAM and the kernel slab |
| `process.csv` | 5 s | CPU time and RSS of each `edgecore`, `containerd`, `containerd-shim-runc-v2`, `edgemesh-agent`, `web`, `node_exporter` and logger process |
| `service.csv` | 10 s | One request to `web` through EdgeMesh from the Pod network, with the node that answered |
| `wifi.csv` | 10 s | Signal, receive bitrate, bytes, packets and airtime sent and received, lost beacons and dropped frames of the link to the access point. The ath10k firmware reports no send bitrate, retries or failures |

`router/soak/collect.sh` copies the logs, EdgeCore's log and the Pod logs from each router to `soak-<run>/edge-1` to `soak-<run>/edge-3` on the cloud node and to `~/.local/share/kubeedge-testbed/soak-<run>` on the Mac. It then builds the SQLite database `soak.db` in that folder. The database has one table per file and a `host` column that names the router. The view `footprint` gives the CPU use in percent of one core and the RSS in MiB of each process per sample.

The importer rejects a mismatched CSV header or row width without replacing an existing database. If it reports old or mixed logs, keep the raw files and separate the runs before re-importing. Naming a collection does not clear the routers’ existing logs.

```sh
router/soak/collect.sh 20261214
sqlite3 ~/.local/share/kubeedge-testbed/soak-20261214/soak.db 'SELECT host, process, AVG(cpu_percent), AVG(rss_mib) FROM footprint GROUP BY host, process'
```

The notebook `results/footprint.ipynb` draws the CPU use and memory of each component from `soak.db`, and the whole router, link, service and Wi-Fi logs over time. It writes the figures as PDF and PNG, with their tables, to the folder that `OUT_DIR` names. It needs `pandas` and `matplotlib`. Open it in Jupyter and choose Run All Cells in the Run menu.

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
