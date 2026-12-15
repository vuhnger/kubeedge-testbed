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

Run campaigns on the Pi from the repository. Start with no web or client workloads. [Remove the demo](docs/setup.md) if you deployed it. Switch the dashboard to the Pi so node-exporter stops on the routers. The operator checks for one EdgeMesh agent and no other running containers on each router.

### Idle baseline

```sh
cloud/dashboard up
kubectl apply -k experiments/idle-baseline
kubectl get campaigns -w
```

The operator records resources and EdgeCore logs for ten minutes. Check the valid and invalid counts at completion. The status field `.folder` points to the journal, raw logs and `campaign.duckdb`. Give a new campaign a new name. Reapplying the same resource keeps its results.

### Rollout pilot

```sh
cloud/dashboard up
kubectl apply -k experiments/rollout-pilot
kubectl get campaign rollout-pilot -w
```

[The pilot](experiments/rollout-pilot/campaign.yaml) runs two Deployments and two DaemonSets in seeded order. The operator pins the manifests and image digests, warms v1 and the client and checks that v2 is absent on each router. It waits for one Ready v1 pod per router, starts the clients and sends one patch after the steady window. A timeout after the patch is a result. A failed setup or measurement is recorded and replaced. Three consecutive invalid attempts block the campaign.

The Pi needs a synchronised external reference. Each router must follow the Pi. The measurements compare router clocks with the Pi, not with UTC, so the check bounds only the hop from each router to the Pi. A router's root distance already includes the Pi's distance to its internet source, because [chrony adds the server's root delay and dispersion to its own](https://github.com/mlichvar/chrony/blob/4.8/ntp_core.c). The hop bound is the router's remaining correction plus half the peer delay and the peer dispersion from [`chronyc ntpdata`](https://chrony-project.org/doc/latest/chronyc.html#ntpdata), plus 15 ppm of drift since that sample, the frequency tolerance in [RFC 5905, section 9.2](https://www.rfc-editor.org/rfc/rfc5905.html#section-9.2). It must stay below 10 ms, one tenth of the request interval. The operator waits before the run and checks again during collection. The check after collection takes the larger of the two bounds and adds 15 ppm of drift over the run. Inspect the raw clock readings and the journal if a check fails.

If only the hop bound prevents a pilot, `kubectl apply -k experiments/rollout-pilot-calibration` runs a separately named calibration campaign. It still requires synchronised clocks and stable boot and daemon identities. Read `over_limit` and `max_hop_bound_ms` in the clocks view. Successful attempts increment Calibrated instead of Valid. Every calibration attempt has `valid = false` in DuckDB. Exclude the entire campaign from timing conclusions. The warm-up and measured campaigns always enforce the bound.

After completion, inspect every attempt before comparing variants.

```sh
folder=$(kubectl get campaign rollout-pilot -o jsonpath='{.status.folder}')
duckdb -readonly "$folder/campaign.duckdb" 'SELECT * FROM attempts ORDER BY attempt'
duckdb -readonly "$folder/campaign.duckdb" 'SELECT run, client, node, has_v1, t_conv, t_v2, delay_ms FROM switches ORDER BY run, client, node'
```

The switch is the first successful v2 send after the last v1 answer for the same client and serving node, within the steady start and cutoff. The delay is signed relative to first cloud convergence. Check coverage and timing ties before interpreting it. A missing switch stays null. For a sensitivity check, `last_v1_reply` estimates the latest v1 response from send time and latency. The `overlapping_reply` flag marks a response arriving after the qualifying v2 send. The `t_v2_after_reply` column gives the first subsequent v2 send using the response cutoff. The requests view distinguishes unsent slots from failed requests. The counts view reports lost records separately. The api, clocks and collector views or tables retain observations from the recorders.

Keep pilot data separate from [warm-up](experiments/rollout-warmup/kustomization.yaml) and [measurement](experiments/rollout-measured/kustomization.yaml). Those campaigns use the same procedure with two and thirty runs per variant respectively. Restore router monitoring with `cloud/dashboard routers` after the last campaign.

### Headlamp

To view campaigns in Headlamp, forward the service through SSH and sign in with a short-lived viewer token. Run these commands on the Mac in separate terminals and open http://localhost:4466.

```sh
ssh -L 4466:localhost:4466 root@100.75.126.113 kubectl -n testbed port-forward service/headlamp 4466
ssh root@100.75.126.113 kubectl -n testbed create token viewer
```

## Folders

- `ansible/` sets up the cloud node and the routers.
- `router/` builds the router image.
- `cloud/` controls dashboard scope on the Pi.
- `manifests/` has the Kubernetes manifests.
- `web/` is the test service that the routers run.
- `collector/` is the measurement collector on the routers, and `operator/` runs campaigns on the Pi.
- `results/` has the soak data scripts and the analysis notebook.
- `docs/` has the lab setup.
