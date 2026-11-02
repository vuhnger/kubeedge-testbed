# KubeEdge testbed

Testbed for measuring service connectivity, recovery and resource overhead of KubeEdge and
EdgeMesh on OpenWrt-class edge nodes under repeated network partitions.

## Daily loop

```sh
uv sync
uv run pytest -q
uv run testbed generate     
uv run testbed check       
```

## Deployment flow

Push to `main`. CI builds the `mgen` and `service-probe` images and pushes them to GHCR (GitHub Container Registry), tagged `main` and with the commit SHA.

## Auto-generated files

These files are auto-generated from changes to the topology file:

- `infra/terraform/envs/*/topology.auto.tfvars.json`
- `infra/ansible/inventory/*.static.yaml`
- `platform/overlays/*/cloudcore-values.yaml`
- `workloads/overlays/*/generated/`

## Generating topology files

Both CI and the code reads auto-generated files, run this command after making changes to topology files:

`uv run testbed generate`

To ensure what's deployed is in sync with the topology, run this command:

`uv run testbed check`

It will tell you whether you forgot to run `uv run testbed generate` after editing the topology.

## Listing active servers in NREC

`openstack --os-cloud nrec server list`

## Getting the nodes on an instance

`ssh debian@<instance-ip-here> 'sudo k3s kubectl get nodes'`

## Fixing pod placements

Sometimes echo pods are placed on the wrong instance. 

Check this with:

`ssh debian@<instance-ip-here> 'sudo k3s kubectl -n testbed-system get pods -l app.kubernetes.io/name=echo'`

`ssh debian@<instance-ip-here> 'sudo k3s kubectl -n testbed-system delete pod echo-<hash-here>`

Re-check, if the listing shows other pod names, delete those pods again.

`ssh debian@<instance-ip-here> 'sudo k3s kubectl -n testbed-system get pods -l app.kubernetes.io/name=echo'`

The experiment won't work unless there is a pod on exp-edge-2 and exp-edge-3.

## Running experiments

`uv run orchestrator run experiments/exp-probe-partition.yaml`

Replace `/experiments/<exp-file-here>` with an experiment file conforming to the experiment template.

## Watching an experiment run

It might be useful for debugging reasons to watch a run live.

Do this with:

`ssh debian@<instance-ip-here> 'sudo k3s kubectl get node exp-edge-2 -w'`

## Licence

MIT, see `LICENSE`. The artefacts this repository builds bundle software under
other licences; see `THIRD-PARTY.md`.
