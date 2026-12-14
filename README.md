# kubeedge-testbed

A KubeEdge and EdgeMesh testbed that measures the footprint of KubeEdge on edge routers.

## Hardware

| Node | Machine | Address |
| --- | --- | --- |
| `cloud` | Raspberry Pi 5 | 10.10.0.10, Tailscale 100.75.126.113 |
| `edge-1` | APU2 router `replicator02` | 10.10.0.11 |
| `edge-2` | APU2 router `replicator04` | 10.10.0.12 |
| `edge-3` | APU2 router `replicator05` | 10.10.0.13 |

The Pi has a cable to the access point and the address 192.168.1.10 on its network. The routers join the access point over Wi-Fi. `docs/setup.md` has the lab setup.

## Log in

```sh
ssh root@100.75.126.113
ssh -J root@100.75.126.113 root@10.10.0.11
ssh -J root@100.75.126.113 root@10.10.0.12
ssh -J root@100.75.126.113 root@10.10.0.13
```

On the Pi, only root's key reaches the routers, so log in with `sudo` and without `-J`. The routers refuse `vuhnger`, which has no key. With `-J`, the Pi logs in to itself and asks for a password, and the routers accept no password.

```sh
sudo ssh root@10.10.0.11
sudo ssh root@10.10.0.12
sudo ssh root@10.10.0.13
```

Root's key at `/root/.ssh/id_ed25519` on the Pi was made by hand, and no playbook creates it. Its public half is the `root@cloud` line in `router/files/etc/dropbear/authorized_keys`, which the routers get from their image. A Pi without that key cannot reach the routers, so use the commands from the Mac instead.

## Install

The first install follows `docs/setup.md`. These commands update an installed testbed.

```sh
cd ansible
uv run ansible-playbook cloud.yaml
uv run ansible-playbook edges.yaml
cd ..
git archive HEAD | ssh root@100.75.126.113 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh-add -l
ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller install
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard up
```

Grafana runs at http://100.75.126.113:3000.

## Run a campaign

A campaign file lists dated runs, as in `experiments/example.yaml`. Times are Oslo time. The controller prepares the routers 7 minutes before each start, so leave at least 12 minutes between runs. Copy the repo to the cloud node, then schedule the campaign:

```sh
ssh root@100.75.126.113 kubeedge-testbed/cloud/controller schedule experiments/example.yaml
```

A systemd unit on the cloud node then starts and finishes each run at its times. EdgeCore on the routers logs only during a run. The cloud node records each run as started, finished or missed, with the cause, in `~/measure/<campaign>/runs.jsonl`. Follow it with `journalctl -u controller-follow@<campaign>`.

## Folders

- `ansible/` sets up the cloud node and the routers.
- `router/` builds the router image.
- `cloud/` has scripts that run on the cloud node: rollout, dashboard and the measurement controller.
- `manifests/` has the Kubernetes manifests.
- `web/` is the test service that the routers run.
- `collector/` is the measurement collector on the routers, and `controller/` starts and stops it.
- `results/` has the soak data scripts and the analysis notebook.
- `docs/` has the lab setup.
