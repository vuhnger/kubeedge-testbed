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

## Metrics

Telegraf runs on each router and writes its samples to the SQLite database `/root/metrics/metrics.db` on the router's disk. It runs with or without the cloud node and starts again after a power cycle. `router/metrics/telegraf.conf` holds what it samples under `[[inputs.<plugin>]]` and where the samples go under `[[outputs.<plugin>]]`.

`router/metrics/install.sh` builds Telegraf with the plugins that the config names and installs it on the three routers. It prints one ping, request and Wi-Fi sample from each router. The build needs `go` and `make` on the Mac. Run the command again after a change to the config.

```sh
router/metrics/install.sh
```

| Table | Interval | Content |
| --- | --- | --- |
| `ping` | 1 s | Round-trip time of one ping to each of the three routers, the router's own address included. `packets_received` is 0 when the reply is lost |
| `cpu` | 5 s | CPU time counters of the whole router in seconds |
| `mem` | 5 s | Memory of the whole router in bytes, among them `total`, `available`, `shared` for files in RAM and the kernel slab |
| `system` | 5 s | Uptime in seconds, which starts over at a reboot |
| `procstat` | 5 s | CPU time in seconds and RSS in bytes of each `edgecore`, `containerd`, `containerd-shim-runc-v2`, `edgemesh-agent`, `web`, `node_exporter` and `telegraf` process |
| `filestat` | 5 s | Size of EdgeCore's log and of the metrics database |
| `http_response` | 10 s | One request to `web` through EdgeMesh from the router, with the response time and the body that names the node that answered. `result` tells a failed request from an answered one |
| `wifi` | 10 s | Signal, receive bitrate, bytes, packets and airtime sent and received, lost beacons and dropped frames of the link to the access point. A router without a link writes no row. The ath10k firmware reports no send bitrate, retries or failures |

Every table has a `timestamp` column in UTC and a `host` column that names the router. The request goes to 10.43.0.80, the address that `manifests/web-service.yaml` gives the `web` Service.

`router/metrics/collect.py` copies the database of each router to `~/.local/share/kubeedge-testbed/metrics-<name>` on the Mac as `edge-1.db` to `edge-3.db` and merges them into `metrics.db` in that folder. It then copies EdgeCore's log and the Pod logs of each router to `edge-1` to `edge-3` there. Telegraf on a router stops for the seconds it takes to copy the database on the router's disk. The routers keep their samples, so a later collection holds the earlier ones too.

```sh
router/metrics/collect.py 20261214
sqlite3 ~/.local/share/kubeedge-testbed/metrics-20261214/metrics.db 'SELECT host, url, COUNT(*), SUM(packets_received = 0) FROM ping GROUP BY host, url'
```

This command empties the database of one router.

```sh
ssh -J root@127.0.0.1:2200 root@10.10.0.11 '/etc/init.d/telegraf stop && rm /root/metrics/metrics.db; /etc/init.d/telegraf start'
```

The notebook `results/footprint.ipynb` draws the run of 4 to 7 December from `soak.db`, the database of the shell logger that Telegraf replaced. It draws the CPU use and memory of each component, and the whole router, link, service and Wi-Fi logs over time. It writes the figures as PDF and PNG, with their tables, to the folder that `OUT_DIR` names. It needs `pandas` and `matplotlib`. Open it in Jupyter and choose Run All Cells in the Run menu.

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
