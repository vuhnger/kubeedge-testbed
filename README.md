# kubeedge-testbed

One cloud node and three edge nodes that run KubeEdge and EdgeMesh. The cloud node is a Debian VM on the Mac with the address 10.10.0.10. The edge nodes are APU2 routers with the router image, at 10.10.0.11 to 10.10.0.13.

## Before the lab

The Mac needs `qemu` and `yq` from Homebrew and an internet connection. `cloud/boot-vm.sh` creates the VM in `~/.local/share/kubeedge-testbed` on its first run.

```sh
cloud/boot-vm.sh
git archive HEAD | ssh -p 2200 root@127.0.0.1 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/install
ssh -p 2200 root@127.0.0.1 poweroff
```

## In the lab

The routers reach the access point over Wi-Fi and need only power once they have joined. Two cables are used. One goes from the Mac's USB Ethernet adapter to a LAN port of the access point and stays there. The other goes from the second LAN port of the access point to each router in turn.

1. Power the access point and the three routers. Plug the adapter into the Mac and cable it to a LAN port of the access point. Give the adapter a fixed address without a gateway, because the Mac otherwise takes its default route from the access point and loses internet.

   ```sh
   networksetup -setmanual "USB 10/100/1000 LAN" 192.168.1.50 255.255.255.0
   ```

   Open the access point's admin page, whose address and password are on its label. Under the WiFi settings, untick the shared settings for 2.4 GHz and 5 GHz, select the 5 GHz band and set SSID `testbed` with WPA2-PSK, channel 48 at 20 MHz and the key that this command prints. Last, disable the DHCP server under Home Networking. The main network of the Zyxel FWA505v2 has no client isolation setting, so there is none to turn off.

   ```sh
   security find-generic-password -s testbed-wifi -a testbed -w
   ```

2. Boot the cloud node bridged to the adapter. `networksetup -listallhardwareports` shows the adapter's interface name, `en7` here. The command asks for the Mac password, because bridging needs root.

   ```sh
   cloud/boot-vm.sh en7
   ```

3. Read the Wi-Fi key and the join token.

   ```sh
   key="$(security find-generic-password -s testbed-wifi -a testbed -w)"
   token="$(ssh -p 2200 root@127.0.0.1 keadm gettoken --kube-config=/etc/rancher/k3s/k3s.yaml)"
   ```

4. Cable the second LAN port of the access point to the rightmost port of `replicator02`, then patch and join it. `router/patch-router.sh` downloads one package, so the Mac needs internet over Wi-Fi here. A router flashed from `router-25.12.6-39a833d` or older needs the patch, a newer one does not.

   ```sh
   router/patch-router.sh replicator02
   ssh replicator02 "join-testbed 1 48 '${key}' '${token}'"
   ```

   Move that cable to the rightmost port of `replicator04`.

   ```sh
   router/patch-router.sh replicator04
   ssh replicator04 "join-testbed 2 48 '${key}' '${token}'"
   ```

   Move that cable to the rightmost port of `replicator05`.

   ```sh
   router/patch-router.sh replicator05
   ssh replicator05 "join-testbed 3 48 '${key}' '${token}'"
   ```

5. Unplug the cable from `replicator05`. The routers reach the cloud node over Wi-Fi from then on and rejoin by themselves after a power cycle.
6. Check that all four nodes are Ready, then roll `web` out.

   ```sh
   ssh -p 2200 root@127.0.0.1 kubectl get nodes
   ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/rollout deployment
   ```

`ssh -p 2200 root@127.0.0.1 poweroff` stops the cloud node, and `cloud/boot-vm.sh en7` starts it again with the cluster as it was.

## Soak log

`router/soak/start.sh` starts a logger on each router that runs until the end time, with or without the cloud node. It writes to `/root/soak` on the router's disk and starts again after a power cycle.

```sh
router/soak/start.sh 2026-12-07T06:00:00Z
```

| File | Interval | Content |
| --- | --- | --- |
| `link.csv` | 1 s | Round-trip time of one ping to each of the other two routers, empty when the reply is lost |
| `node.csv` | 5 s | CPU counters from `/proc/stat`, `MemTotal` and `MemAvailable` |
| `process.csv` | 5 s | CPU time and RSS of each `edgecore`, `containerd`, `containerd-shim-runc-v2`, `edgemesh-agent`, `web`, `node_exporter` and logger process |
| `service.csv` | 10 s | One request to `web` through EdgeMesh from the Pod network, with the node that answered |
| `wifi.csv` | 10 s | Signal, bitrates, retries and failures of the link to the access point |

`router/soak/collect.sh` copies the logs and EdgeCore's log from each router to `soak/edge-1` to `soak/edge-3` on the cloud node and to `~/.local/share/kubeedge-testbed/soak` on the Mac. It then builds the SQLite database `soak.db` in that folder, with one table per file and a `host` column that names the router. The view `footprint` gives the CPU use in percent of one core and the RSS in MiB of each process per sample.

```sh
router/soak/collect.sh
sqlite3 ~/.local/share/kubeedge-testbed/soak/soak.db 'SELECT host, process, AVG(cpu_percent), AVG(rss_mib) FROM footprint GROUP BY host, process'
```

The notebook `results/footprint.ipynb` draws the CPU use and memory of each component from `soak.db` and writes the figure as PDF and PNG with its table to the folder that `OUT_DIR` names. It needs `pandas` and `matplotlib`. Open it in Jupyter and choose Run All Cells in the Run menu.

```sh
jupyter lab results/footprint.ipynb
```

This runs it from the shell without opening it.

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
