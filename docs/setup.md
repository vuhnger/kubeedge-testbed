# Setup

Run every command from the root of the repo.

## Before the lab

The Mac needs `qemu` and `yq` from Homebrew and an internet connection. `cloud/boot-vm.sh` creates the VM in `~/.local/share/kubeedge-testbed` on its first run.

```sh
cloud/boot-vm.sh
git archive HEAD | ssh -p 2200 root@127.0.0.1 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/install
ssh -p 2200 root@127.0.0.1 poweroff
```

## In the lab

The routers reach the access point over Wi-Fi and need only power once they have joined. The setup uses two cables. One goes from the Mac's USB Ethernet adapter to a LAN port of the access point and stays there. The other goes from the second LAN port of the access point to each router in turn.

1. Power the access point and the three routers. Plug the adapter into the Mac and cable it to a LAN port of the access point. Give the adapter a fixed address without a gateway. With a gateway, the Mac takes its default route from the access point and loses internet.

   ```sh
   networksetup -setmanual "USB 10/100/1000 LAN" 192.168.1.50 255.255.255.0
   ```

   Open the access point's admin page. Its address and password are on its label. Under the WiFi settings, untick the shared settings for 2.4 GHz and 5 GHz and select the 5 GHz band. Set SSID `testbed` with WPA2-PSK, channel 48 at 20 MHz and the key that this command prints.

   ```sh
   security find-generic-password -s testbed-wifi -a testbed -w
   ```

   Last, disable the DHCP server under Home Networking. The main network of the Zyxel FWA505v2 has no client isolation setting, so there is none to turn off.

2. Boot the cloud node bridged to the adapter. `networksetup -listallhardwareports` shows the adapter's interface name, `en7` here. The command asks for the Mac password, because bridging needs root.

   ```sh
   cloud/boot-vm.sh en7
   ```

3. Read the Wi-Fi key and the join token.

   ```sh
   key="$(security find-generic-password -s testbed-wifi -a testbed -w)"
   token="$(ssh -p 2200 root@127.0.0.1 keadm gettoken --kube-config=/etc/rancher/k3s/k3s.yaml)"
   ```

4. Cable the second LAN port of the access point to the rightmost port of `replicator02`, then patch and join it. `router/patch-router.sh` downloads one package, so the Mac needs internet over Wi-Fi here. A router flashed from an image built at commit `39a833d` or older needs the patch. A newer one does not.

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
7. Install the collector on the routers. The controller on the cloud node reaches them with the Mac's key, so add the key to the SSH agent and forward the agent with `-A`.

   ```sh
   ssh-add
   ssh -A -p 2200 root@127.0.0.1 kubeedge-testbed/cloud/controller install
   ```
