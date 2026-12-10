# Setup

Run every command from the root of the repo.

## Before the lab

The cloud node is a Raspberry Pi 5 with Raspberry Pi OS. Write the OS to its SD card with Raspberry Pi Imager, with the hostname `trjohan-horse`, the user `vuhnger`, SSH and a Wi-Fi network that has internet. Then copy the repo to the Pi and prepare it as root.

```sh
git archive HEAD | ssh vuhnger@trjohan-horse.local 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh -t vuhnger@trjohan-horse.local sudo kubeedge-testbed/cloud/prepare-pi
ssh -t vuhnger@trjohan-horse.local sudo reboot
```

`cloud/prepare-pi` gives root the keys in `router/files/etc/dropbear/authorized_keys` and turns on the memory cgroup, which k3s needs. It gives `eth0` the testbed address 10.10.0.10 and the address 192.168.1.10 on the access point's network, with the access point as gateway. It also installs Tailscale and prints a login link the first time. A Pi that joins Tailscale again gets a new address, which `tailscale ip -4` prints. Replace 100.75.126.113 in this file and in `README.md` with it.

After the reboot, install the cloud node.

```sh
git archive HEAD | ssh root@100.75.126.113 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh root@100.75.126.113 kubeedge-testbed/cloud/install
```

## In the lab

The routers reach the access point over Wi-Fi and need only power once they have joined. The access point has two LAN ports. The Pi uses the first, and its cable stays there. The second cable goes from the Mac's USB Ethernet adapter to the second LAN port and later to each router in turn.

1. Cable the Pi to the first LAN port of the access point. Power the access point, the Pi and the three routers. Plug the adapter into the Mac and cable it to the second LAN port. Give the adapter a fixed address without a gateway. With a gateway, the Mac takes its default route from the access point and loses internet.

   ```sh
   networksetup -setmanual "USB 10/100/1000 LAN" 192.168.1.50 255.255.255.0
   ```

   Open the access point's admin page. Its address and password are on its label. Under the WiFi settings, untick the shared settings for 2.4 GHz and 5 GHz and select the 5 GHz band. Set SSID `testbed` with WPA2-PSK, channel 48 at 20 MHz and the key that this command prints.

   ```sh
   security find-generic-password -s testbed-wifi -a testbed -w
   ```

   Last, disable the DHCP server under Home Networking. The main network of the Zyxel FWA505v2 has no client isolation setting, so there is none to turn off.

2. Read the Wi-Fi key and the join token. The Mac reaches the Pi over the cable here, with or without a SIM in the access point.

   ```sh
   key="$(security find-generic-password -s testbed-wifi -a testbed -w)"
   token="$(ssh root@192.168.1.10 keadm gettoken --kube-config=/etc/rancher/k3s/k3s.yaml)"
   ```

3. Move the Mac's cable from the access point to the rightmost port of `replicator02`, then patch and join it. `router/patch-router.sh` downloads one package, so the Mac needs internet over Wi-Fi here. A router flashed from an image built at commit `39a833d` or older needs the patch. A newer one does not.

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

4. Unplug the cable from `replicator05`. The routers reach the cloud node over Wi-Fi from then on and rejoin by themselves after a power cycle.
5. Check that all four nodes are Ready, then roll `web` out. The commands from here on reach the Pi over Tailscale and need the SIM in the access point. Without it, cable the Mac to the second LAN port again and use `root@192.168.1.10`.

   ```sh
   ssh root@100.75.126.113 kubectl get nodes
   ssh root@100.75.126.113 kubeedge-testbed/cloud/rollout deployment
   ```
6. Install the collector on the routers. The controller on the cloud node reaches them with the Mac's key, so add the key to the SSH agent and forward the agent with `-A`.

   ```sh
   ssh-add
   ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller install
   ```
