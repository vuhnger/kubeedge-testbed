# kubeedge-testbed

KubeEdge and EdgeMesh on one Raspberry Pi 5 cloud node and three APU2 routers. Lab setup is in `docs/setup.md`. Run commands from the repo root.

## Nodes

| Node | Machine | Address | SSH |
| --- | --- | --- | --- |
| `cloud` | Raspberry Pi 5 | 10.10.0.10, Tailscale 100.75.126.113, 192.168.1.10 | `ssh root@100.75.126.113` |
| `edge-1` | `replicator02` | 10.10.0.11 | `ssh -J root@100.75.126.113 root@10.10.0.11` |
| `edge-2` | `replicator04` | 10.10.0.12 | `ssh -J root@100.75.126.113 root@10.10.0.12` |
| `edge-3` | `replicator05` | 10.10.0.13 | `ssh -J root@100.75.126.113 root@10.10.0.13` |

Router keys: `router/files/etc/dropbear/authorized_keys` (Mac, Pi, VPS). Pi root keys: `ansible/files/cloud-root-keys` (Mac, and the VPS for jumping to the routers only).

The routers' `/tmp` and `/var` are RAM. Keep everything you write on a router under `/root`.

## Commands

```sh
ssh root@100.75.126.113 kubectl get nodes
ssh -J root@100.75.126.113 root@10.10.0.11 tail /root/measure/edgecore.log
git archive HEAD | ssh root@100.75.126.113 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh root@100.75.126.113 kubeedge-testbed/cloud/rollout deployment
ssh root@100.75.126.113 kubeedge-testbed/cloud/rollout daemonset
ssh-add && ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller install
ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller start pilot r001
ssh -A root@100.75.126.113 kubeedge-testbed/cloud/controller finish pilot r001
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard up
ssh root@100.75.126.113 kubeedge-testbed/cloud/dashboard routers
```

Grafana: http://100.75.126.113:3000. Run `dashboard up` before a measured run so no exporter runs on the routers.

## Soak results

```sh
results/collect-soak.sh ~/.local/share/kubeedge-testbed/soak-20261214
results/import-soak.sh ~/.local/share/kubeedge-testbed/soak-20261214
jupyter nbconvert --to notebook --execute --inplace results/footprint.ipynb
```

## Health check

The VPS checks the cloud node every 5 minutes and posts to ntfy. Its config is in the infra repo.
