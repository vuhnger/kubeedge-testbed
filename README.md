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
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard up
```

Grafana runs at http://100.75.126.113:3000.

## Run a campaign

The idle baseline needs the routers free of web, client and node-exporter containers. Use the cloud-only dashboard during measurement. On the Pi, run these commands in the repository.

```sh
kubectl apply -k experiments/idle-baseline
kubectl get campaigns -w
```

The operator records resources and EdgeCore logs for ten minutes. Check the valid and invalid counts at completion. The status field `.folder` points to the journal, raw logs and `campaign.duckdb`. Give a new campaign a new name. Reapplying the same resource keeps its results.

To view campaigns in Headlamp, forward the service through SSH and sign in with a short-lived viewer token. Run these commands on the Mac in separate terminals and open http://localhost:4466.

```sh
ssh -L 4466:localhost:4466 root@100.75.126.113 kubectl -n testbed port-forward service/headlamp 4466
ssh root@100.75.126.113 kubectl -n testbed create token viewer
```

## Folders

- `ansible/` sets up the cloud node and the routers.
- `router/` builds the router image.
- `cloud/` has scripts that run on the cloud node: rollout and dashboard.
- `manifests/` has the Kubernetes manifests.
- `web/` is the test service that the routers run.
- `collector/` is the measurement collector on the routers, and `operator/` runs campaigns on the Pi.
- `results/` has the soak data scripts and the analysis notebook.
- `docs/` has the lab setup.
