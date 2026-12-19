# Setup

Run every command from the root of the repo.

## Before the lab

Ansible sets up the cloud node and the routers from the Mac. The playbooks, the inventory and the templates are in `ansible/`. The Mac needs `uv`, which installs Ansible from `pyproject.toml`, and the collections in `ansible/requirements.yaml`.

```sh
uv sync
(cd ansible && uv run ansible-galaxy collection install -r requirements.yaml)
```

The cloud node is a Raspberry Pi 5 with Raspberry Pi OS. Write the OS to its SD card with Raspberry Pi Imager, with the hostname `cloud`, the user `vuhnger`, SSH and a Wi-Fi network that has internet. The first run logs in as that user and asks for its password for `sudo`.

```sh
cd ansible
uv run ansible-playbook cloud.yaml -e ansible_host=cloud.local -e ansible_user=vuhnger --ask-become-pass
```

`cloud.yaml` gives root the keys in `router/files/etc/dropbear/authorized_keys` and turns on the memory cgroup that k3s needs, which takes a reboot. It gives `eth0` the testbed address 10.10.0.10 and the address 192.168.1.10 on the access point's network, with the access point as gateway. It installs Tailscale, the registry, k3s, CloudCore and EdgeMesh, and builds the `web` and `client` images. Log the Pi in to Tailscale once.

```sh
ssh -t root@cloud.local tailscale up
```

Store the address that `tailscale ip -4` prints on the Pi in Keychain, where `ansible/inventory.yaml` reads it. A Pi that joins Tailscale again gets a new address, so store it again with `-U`.

```sh
security add-generic-password -U -s testbed-cloud -a address -w <address>
TESTBED_CLOUD="$(security find-generic-password -s testbed-cloud -a address -w)" && export TESTBED_CLOUD
```

Later runs need no options. They build and push `web` and `client` again, so they always report at least that change.

```sh
uv run ansible-playbook cloud.yaml
```

## In the lab

The routers reach the access point over Wi-Fi and need only power once they have joined. The access point has two LAN ports. The Pi uses the first, and its cable stays there. The second cable goes from the Mac's USB Ethernet adapter to the second LAN port and later to each router in turn.

1. Cable the Pi to the first LAN port of the access point. Power the access point, the Pi and the three routers. Plug the adapter into the Mac and cable it to the second LAN port. Give the adapter a fixed address without a gateway. With a gateway, the Mac takes its default route from the access point and loses internet.

   ```sh
   networksetup -setmanual "USB 10/100/1000 LAN" 192.168.1.50 255.255.255.0
   ```

   Open the access point's admin page. Its address and password are on its label. Under the WiFi settings, untick the shared settings for 2.4 GHz and 5 GHz and select the 5 GHz band. Set the SSID and key that these commands print, with WPA2-PSK and channel 48 at 20 MHz. `edges.yaml` reads both from Keychain. A Mac without them needs them stored first, the SSID as the access point broadcasts it. The second command prompts for the key without echoing it, and fails without a change if Keychain already has one. WPA2-PSK takes 8 to 63 printable ASCII characters. Neither the SSID nor the key may start or end with whitespace of any kind, because the Keychain lookup in `ansible/inventory.yaml` strips it. A random one of 32 characters, as `openssl rand -base64 24` prints, works.

   ```sh
   security add-generic-password -U -s testbed-wifi -a ssid -w '<SSID>'
   security add-generic-password -s testbed-wifi -a testbed -w
   security find-generic-password -s testbed-wifi -a ssid -w
   security find-generic-password -s testbed-wifi -a testbed -w
   ```

   Last, disable the DHCP server under Home Networking. The main network of the Zyxel FWA505v2 has no client isolation setting, so there is none to turn off.

2. Move the Mac's cable from the access point to the rightmost port of `replicator02` and join it. `edges.yaml` reads the join token from the cloud node over Tailscale, so the access point needs its SIM here. It reads the Wi-Fi key from Keychain. `over_cable` makes Ansible reach the router through the alias `replicator02` in `~/.ssh/config` instead of through the cloud node. A router flashed from an image built at commit `39a833d` or older lacks `iptables-mod-extra`, so the Mac downloads it and installs it on the router. The Mac needs internet over Wi-Fi for that.

   ```sh
   cd ansible
   uv run ansible-playbook edges.yaml --limit cloud,edge-1 -e over_cable=true
   ```

   Move that cable to the rightmost port of `replicator04`.

   ```sh
   uv run ansible-playbook edges.yaml --limit cloud,edge-2 -e over_cable=true
   ```

   Move that cable to the rightmost port of `replicator05`.

   ```sh
   uv run ansible-playbook edges.yaml --limit cloud,edge-3 -e over_cable=true
   ```

3. Unplug the cable from `replicator05`. The routers reach the cloud node over Wi-Fi from then on and rejoin by themselves after a power cycle. The full playbook installs the collector and pins the router host keys for the operator on the Pi.

   ```sh
   uv run ansible-playbook edges.yaml
   ```

4. Copy the repo to the Pi for the scripts under `cloud/`. Check that all four nodes are Ready. Leave the routers free for campaigns.

   ```sh
   cd ..
   git archive HEAD | ssh root@$TESTBED_CLOUD 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
   ssh root@$TESTBED_CLOUD kubectl get nodes
   ```

For a separate web demo, run the following on the Pi from the repository. Skip it when preparing a campaign.

```sh
kubectl apply -f manifests/web-service.yaml -f manifests/web-deployment.yaml
```

The operator refuses to replace a demo. If you started it, verify that both objects are still yours, then remove them and wait for the pods to disappear before starting a campaign.

```sh
kubectl delete -f manifests/web-deployment.yaml -f manifests/web-service.yaml --wait=true
kubectl wait --for=delete pod -l app=web --timeout=5m
```
