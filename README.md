# kubeedge-testbed

A KubeEdge and EdgeMesh testbed that measures the footprint of KubeEdge on edge routers.

## Hardware

| Node | Machine | Address |
| --- | --- | --- |
| `cloud` | Raspberry Pi 5 | 10.10.0.10, Tailscale address in Keychain |
| `edge-1` | APU2 router `replicator02` | 10.10.0.11 |
| `edge-2` | APU2 router `replicator04` | 10.10.0.12 |
| `edge-3` | APU2 router `replicator05` | 10.10.0.13 |

The Pi has a cable to the access point and the address 192.168.1.10 on its network. The routers join the access point over Wi-Fi. `docs/setup.md` has the lab setup.

## Log in

The Pi's Tailscale address is in Keychain. Export it in each shell that runs the commands below. If Keychain has no such item, the lookup fails and nothing is exported.

```sh
TESTBED_CLOUD="$(security find-generic-password -s testbed-cloud -a address -w)" && export TESTBED_CLOUD
ssh root@$TESTBED_CLOUD
ssh -J root@$TESTBED_CLOUD root@10.10.0.11
ssh -J root@$TESTBED_CLOUD root@10.10.0.12
ssh -J root@$TESTBED_CLOUD root@10.10.0.13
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
git archive HEAD | ssh root@$TESTBED_CLOUD 'mkdir -p kubeedge-testbed && tar -x -C kubeedge-testbed'
ssh root@$TESTBED_CLOUD kubeedge-testbed/cloud/dashboard up
```

Grafana runs at http://$TESTBED_CLOUD:3000.

## Run a campaign

Run campaigns on the Pi from the repository. Start with no web or client workloads. [Remove the demo](docs/setup.md) if you deployed it. Switch the dashboard to the Pi so node-exporter stops on the routers. The operator checks for one EdgeMesh agent and no other running containers on each router. It also stops the campaign when a router has leftover files: `/root/scratch` exists, `/tmp` holds more than 4 MiB, or less than 88% of memory is available. `/tmp` is RAM on the routers. Idle routers hold 0.5 MiB there and 94% of memory available, and no recorded run went below 91%. The collector records the `/tmp` file system every second next to memory.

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

The Pi follows the University of Oslo time servers `ntp1.uio.no` and `ntp2.uio.no`, and each router must follow the Pi. The clock check follows [OWAMP](https://www.rfc-editor.org/rfc/rfc4656.html#section-4.1.2) and [RFC 7679, section 3.7](https://www.rfc-editor.org/rfc/rfc7679.html#section-3.7). Each host's error is chrony's own bound, the [root distance plus the remaining correction](https://chrony-project.org/doc/latest/chronyc.html#tracking). The operator reads it before and after each run. It also takes the largest `Max. error` that chrony wrote to its [tracking log](https://chrony-project.org/doc/latest/chrony.conf.html#log) during the run, so slews and drift between the two readings are covered. The bound for a router and the Pi is the sum of their two bounds. No bound rejects a run. A run fails only if a clock was unsynchronised, followed another source, or restarted.

The `switches` view compares each client's switch to v2 with the Pi's convergence. It reports `clock_bound_ms` and sets `switch_order` to before or after only when the difference exceeds the bound, as [Spanner's TrueTime](https://research.google/pubs/spanner-googles-globally-distributed-database-2/) orders events. Otherwise it is undecided. The client logs whole milliseconds, so one more millisecond is allowed on the client side.

The 14 December pilot ran as a calibration campaign under an earlier rule that rejected runs above 10 ms. `kubectl apply -k experiments/rollout-pilot-calibration` still runs one. It requires synchronised clocks and stable boot and daemon identities. Read `max_window_combined_ms` in the clocks view. Successful attempts increment Calibrated instead of Valid. Every calibration attempt has `valid = false` in DuckDB. Exclude the entire campaign from timing conclusions.

After completion, inspect every attempt before comparing variants.

```sh
folder=$(kubectl get campaign rollout-pilot -o jsonpath='{.status.folder}')
duckdb -readonly "$folder/campaign.duckdb" 'SELECT * FROM attempts ORDER BY attempt'
duckdb -readonly "$folder/campaign.duckdb" 'SELECT run, client, node, has_v1, t_conv, t_v2, delay_ms FROM switches ORDER BY run, client, node'
```

The switch is the first successful v2 send after the last v1 answer for the same client and serving node, within the steady start and cutoff. The delay is signed relative to first cloud convergence. Check coverage and timing ties before interpreting it. A missing switch stays null. For a sensitivity check, `last_v1_reply` estimates the latest v1 response from send time and latency. The `overlapping_reply` flag marks a response arriving after the qualifying v2 send. The `t_v2_after_reply` column gives the first subsequent v2 send using the response cutoff. The requests view distinguishes unsent slots from failed requests. The counts view reports lost records separately. The api, clocks and collector views or tables retain observations from the recorders.

Keep pilot data separate from [warm-up](experiments/rollout-warmup/kustomization.yaml) and [measurement](experiments/rollout-measured/kustomization.yaml). Those campaigns use the same procedure with two and thirty runs per variant respectively. Restore router monitoring with `cloud/dashboard routers` after the last campaign.

### Cut pilot

```sh
cloud/dashboard up
kubectl apply -k experiments/rollout-cut-pilot
kubectl get campaign rollout-cut-pilot -w
```

[The cut pilot](experiments/rollout-cut-pilot/kustomization.yaml) adds a `cut` step right after the patch. Each variant sets the cut length, so the six variants pair both controllers with 60, 150 and 360 s. On each router the cut adds the nftables table `testbed-cut` for at most 600 s. It drops all traffic to and from the Pi except the Pi's SSH to the router and the router's NTP queries to the Pi. Traffic between routers is not touched. The router deletes the table by itself after the cut length, even if the operator stops. `ready` refuses to start a run while the table exists. The `cuts` view gives each router's cut and restore times from its own clock.

To restore a router by hand, run `nft delete table inet testbed-cut` on it.

### Cut diagnostic and fix

```sh
cloud/dashboard up
kubectl apply -k experiments/rollout-cut-diagnostic
kubectl get campaign rollout-cut-diagnostic -w
```

[The diagnostic campaign](experiments/rollout-cut-diagnostic/kustomization.yaml) runs ten 150 s cuts and ten controls per controller. A control sets `cut: 0s`, so the cut step does nothing. The `edgemesh` recorder copies each router's EdgeMesh log from the start of the run and loads it into the `mesh` view. Each request EdgeMesh forwards logs one dial with the target pod and node. A failed dial logs the endpoint and the error. EdgeMesh runs with `--v=1`, so it also logs each endpoint list it applies.

The `outages` view groups each client's consecutive failed requests and gives their start relative to the patch and to the restore. The `stalls` view lists every gap of more than 5 s between successful EdgeMesh dials on a router during a run, with the failed dials in it. A stall that no dial ends before the end of the run is `open`.

[The fix campaign](experiments/rollout-cut-fix/kustomization.yaml) repeats the cut variants with the EdgeMesh build in [`edgemesh/`](edgemesh/Dockerfile). [The patch](edgemesh/dial.patch) dials each connection in its own goroutine and bounds every dial, so a dial to a deleted pod no longer stops the proxy from accepting other connections. Build the image on the Mac, load it into the registry and install it before the campaign:

```sh
docker buildx create --name testbed-oci --driver docker-container
docker buildx build --builder testbed-oci --platform linux/amd64,linux/arm64 --output type=oci,dest=edgemesh-dial.tar edgemesh
scp edgemesh-dial.tar root@$TESTBED_CLOUD:
ssh root@$TESTBED_CLOUD skopeo copy --all --dest-tls-verify=false oci-archive:edgemesh-dial.tar docker://localhost:5000/edgemesh-agent:v1.17.0-dial
cd ansible && uv run ansible-playbook cloud.yaml -e edgemesh_tag=v1.17.0-dial
```

Run `cloud.yaml` without `-e` to return to the release.

[The mixed campaign](experiments/rollout-cut-mix/kustomization.yaml) runs both images in one campaign in seeded order. A variant's `edgemesh` field names the image. Before every run the operator sets the `edgemesh-agent` DaemonSet to that image by index digest, restarts all four agents and waits until each runs it. Clients start only after every router gets an answer from EdgeMesh's local listener for the run's service. At the end the operator restores the image the DaemonSet had before.

[The aging campaigns](experiments/rollout-cut-age/kustomization.yaml) run twenty 150 s DaemonSet cuts each with the release image. Their variant names no image, so the operator never restarts EdgeMesh. Restart the agents once before each campaign, so that agent age grows with run order. First check that the DaemonSet runs the release, `registry.cloud:5000/edgemesh-agent:v1.17.0`, and run `cloud.yaml` if it does not:

```sh
kubectl -n kubeedge get daemonset edgemesh-agent -o jsonpath='{.spec.template.spec.containers[0].image}'
kubectl -n kubeedge rollout restart daemonset/edgemesh-agent
kubectl -n kubeedge rollout status daemonset/edgemesh-agent
kubectl apply -k experiments/rollout-cut-age
```

[The second block](experiments/rollout-cut-age-2/kustomization.yaml) is the same campaign under another name. Wait until `rollout-cut-age` is `Done`, then check the image, restart the agents and wait for the rollout again before applying it.

[The trace campaign](experiments/rollout-cut-trace/kustomization.yaml) is the aging campaign with six runs and the `edgehub` recorder. Restart the agents once before it, as before an aging block. `edgehub` makes each router capture the packet headers of its EdgeCore link to the cloud (TCP port 10000) to `capture-<router>.pcap` in each run folder. It samples that socket's line in `/proc/net/tcp` every second to `sockets-<router>.log`. It also turns on the `edgecore` recorder and starts EdgeCore with `--vmodule=edgehub=4,process=4,websocket=4`. tcpdump keeps 128 bytes of each packet, writes them straight to disk and stops after 200,000 packets or an hour. A run whose tcpdump stopped before the end is invalid.

[The staggered-restore campaign](experiments/rollout-cut-lag/kustomization.yaml) is the mixed campaign with the release image in both variants and the `edgehub` recorder. A variant's `lag` holds one router's cut that much longer than the others', so that router reconnects later. The held router rotates through the routers in name order by attempt number, edge-1 in attempt 1, edge-2 in attempt 2 and so on, and each router's `cut-<router>.jsonl` records its own restore. `daemonset-150s-lag15` holds one router 15 s, one keepalive period, and `daemonset-150s-even` restores all three together. The operator restarts the agents before every run, as in the mixed campaign.

[The aligned staggered-restore campaign](experiments/rollout-cut-lag-aligned/kustomization.yaml) adds `restartEdgeCore: true`. Before it restarts the agents for a run, the operator then restarts EdgeCore on all routers at once and waits until each has a new connection to the cloud. When the campaign records EdgeCore logs, it switches logging on before that restart, so the logging switch never restarts EdgeCore under the new agents. EdgeHub's 15 s keepalive starts at that connection, so every run begins with the routers' keepalives in step. The restart comes before the agents', and not on a retry that finds the agents already switched, because an EdgeCore restart under running agents would leave their MetaServer watches to the cloud.

[The lag dose campaign](experiments/rollout-cut-lag-dose/kustomization.yaml) is the aligned campaign with five variants that hold one router back 0, 2, 4, 6 or 8 s, six runs each. It measures how the chance of a timeout outage grows with the reconnect spread between 0 and about 10 s.

[The image campaign under a lag](experiments/rollout-cut-lag-image/kustomization.yaml) is the aligned campaign with one router held back 8 s in every run, ten runs with the release image and ten with the dial patch, in seeded order. It tests whether the patch removes the timeout outages that a late router causes.

### Headlamp

To view campaigns in Headlamp, forward the service through SSH and sign in with a short-lived viewer token. Run these commands on the Mac in separate terminals and open http://localhost:4466.

```sh
ssh -L 4466:localhost:4466 root@$TESTBED_CLOUD kubectl -n testbed port-forward service/headlamp 4466
ssh root@$TESTBED_CLOUD kubectl -n testbed create token viewer
```

## Folders

- `ansible/` sets up the cloud node and the routers.
- `router/` builds the router image.
- `cloud/` controls dashboard scope on the Pi.
- `manifests/` has the Kubernetes manifests.
- `web/` is the test service that the routers run.
- `collector/` is the measurement collector on the routers, and `operator/` runs campaigns on the Pi.
- `tools/` has the soak data scripts. The analysis notebooks and their data are in a separate private repository.
- `docs/` has the lab setup.
