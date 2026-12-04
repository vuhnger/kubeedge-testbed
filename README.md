# kubeedge-testbed

One cloud node and three edge nodes that run KubeEdge and EdgeMesh. The cloud node is a Debian VM on the Mac with the address 10.10.0.10. The edge nodes are APU2 boards with the router image, at 10.10.0.11 to 10.10.0.13.

## Before the lab

The Mac needs `qemu` and `yq` from Homebrew and an internet connection. `cloud/boot-vm.sh` creates the VM in `~/.local/share/kubeedge-testbed` on its first run.

```sh
cloud/boot-vm.sh
git archive HEAD | ssh -p 2200 root@127.0.0.1 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/install
ssh -p 2200 root@127.0.0.1 poweroff
```

## In the lab

1. Set the access point to SSID `testbed` with WPA2, channel 48 at 20 MHz, and the key that the command in step 3 prints. Turn off its client isolation and its DHCP server.
2. Plug in the Mac's Ethernet adapter and boot the cloud node bridged to it. `networksetup -listallhardwareports` shows the adapter's interface name, `en7` here. The command asks for the Mac password, because bridging needs root.

   ```sh
   cloud/boot-vm.sh en7
   ```

3. Read the Wi-Fi key and the join token.

   ```sh
   key="$(security find-generic-password -s testbed-wifi -a testbed -w)"
   token="$(ssh -p 2200 root@127.0.0.1 keadm gettoken --kube-config=/etc/rancher/k3s/k3s.yaml)"
   ```

4. Cable the adapter to the rightmost port of each board in turn and join it. `replicator02` is edge node 1, `replicator04` is 2 and `replicator05` is 3. `router/patch-board.sh` downloads one package, so the Mac needs internet over Wi-Fi here. A board flashed from `router-25.12.6-39a833d` or older needs the patch, a newer one does not.

   ```sh
   router/patch-board.sh replicator02
   ssh replicator02 "join-testbed 1 48 '${key}' '${token}'"
   ```

5. Move the cable from the last board to a LAN port of the access point.
6. Check that all four nodes are Ready, then roll `web` out.

   ```sh
   ssh -p 2200 root@127.0.0.1 kubectl get nodes
   ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/rollout deployment
   ```

`ssh -p 2200 root@127.0.0.1 poweroff` stops the cloud node, and `cloud/boot-vm.sh en7` starts it again with the cluster as it was.

## Dashboard

```sh
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/dashboard up
```

Grafana then shows CPU, memory, network and disk for the four nodes at http://localhost:3300. The first `up` downloads three images, so run it once before the lab. Every node runs a node exporter, and Prometheus on the cloud node reads each one every 5 s over the testbed link. Take the dashboard down before a measured run, because that traffic and the exporter add to what the run measures.

```sh
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/dashboard down
```
