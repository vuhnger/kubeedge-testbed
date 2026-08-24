# KubeEdge testbed

Testbed for measuring service connectivity, recovery and resource overhead of KubeEdge and
EdgeMesh on OpenWrt-class edge nodes under repeated network partitions.

Two environments run the same manifests: **staging** verifies that a change deploys and that
service DNS answers, **exp** runs the measurements. Both are described by a topology file and
reconciled from Git by Flux.

## Layout

| Path | What lives there |
| --- | --- |
| `topology/` | One file per environment: which nodes exist, their role, OS, interfaces and resource ceilings. Everything below is derived from these. |
| `versions.yaml` | Pinned versions of OpenWrt, Kubernetes, KubeEdge, EdgeMesh, Flux and MGEN. |
| `tools/testbed/` | Generator that turns a topology file into Terraform variables, an Ansible inventory, a cluster ConfigMap and the CloudCore values patch. |
| `tools/orchestrator/` | Runs an experiment: injects `tc netem` impairment, drives MGEN traffic, collects logs. |
| `infra/terraform/` | NREC (OpenStack) instances for each environment, and the GitHub repository settings under `github/`. |
| `infra/ansible/` | Node preparation and inventories. |
| `images/openwrt/` | ImageBuilder recipe producing one qcow2 for NREC and one flashable image for the physical routers. |
| `platform/` | CloudCore and EdgeMesh, pinned by Git tag, as Flux HelmReleases. |
| `workloads/` | MGEN sender/receiver, the edge metrics collector, Postgres and Grafana. |
| `clusters/` | Flux entrypoint per environment. |
| `experiments/` | Experiment plans. |

## Daily loop

```sh
uv sync
uv run pytest -q
uv run testbed generate     # after editing any topology file
uv run testbed check        # what CI enforces
```

Nothing under `infra/terraform/envs/*/topology.auto.tfvars.json`,
`infra/ansible/inventory/*.static.yaml`, `platform/overlays/*/cloudcore-values.yaml` or
`workloads/overlays/*/generated/` is edited by hand. Change the topology file and regenerate.

## Deployment flow

1. Push to `main`. CI builds `mgen` and `edge-metrics-collector` to GHCR and commits a bump of
   the staging overlay to the new `sha-` tag.
2. Flux reconciles the staging cluster and runs the service-connectivity smoke job.
3. release-please keeps a release PR open. Merging it cuts a version.
4. `promote-to-exp` retags the exact images staging verified with the release version and opens
   a PR bumping the exp overlay. Merging that PR deploys to exp.

No step rebuilds an image between staging and exp: the same digest is promoted.

## Repository settings

The GitHub repository is managed by `infra/terraform/github`, so merge settings,
workflow permissions and vulnerability alerts are versioned rather than clicked.
Actions must be allowed to create pull requests or release-please and the promotion
workflow fail; that is `github_workflow_repository_permissions` in that stack.

```sh
cd infra/terraform/github
GITHUB_TOKEN=$(gh auth token) GITHUB_OWNER=vuhnger terraform apply
```

State is local and gitignored. Branch protection is behind
`enable_branch_protection` because it needs a paid plan on a private repository.

`version.txt` holds the version release-please manages. Do not edit it by hand.

## Before the first apply

- Get an NREC API password at https://access.nrec.no, "Reset API password". NREC
  authenticates with your Feide username and that password; it has no application credentials.
  Copy `infra/openstack/clouds.yaml.example` to `~/.config/openstack/clouds.yaml` and
  `secure.yaml.example` to `~/.config/openstack/secure.yaml`, put the password in `secure.yaml`
  only, and `chmod 600` both. Pick `PRIVATE-victou.uio.no` as the project: resources in the
  DEMO project can be terminated at any time.
- Check what the quota allows before applying:
  `openstack --os-cloud nrec quota show`. The topology asks for 7 instances and 9 vCPUs on top
  of what is already running.
- Only the cloud node accepts management traffic. The edge nodes are reachable through it, and
  the generated inventory carries the jump host.
- Publish the OpenWrt image with `make openwrt-publish QCOW2=<path>`. The name it prints carries
  the image digest and must appear as `edge_image` in the topology.
- Set `cluster.advertise_address` in the topology file once the cloud node has an address, then
  regenerate.

## Licence

MIT, see `LICENSE`. The artefacts this repository builds bundle software under
other licences; see `THIRD-PARTY.md`.
