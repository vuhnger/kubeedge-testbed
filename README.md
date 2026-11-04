# KubeEdge testbed

Testbed for measuring service connectivity, recovery and resource overhead of KubeEdge and
EdgeMesh on OpenWrt-class edge nodes under repeated network partitions.

## First-time setup

```sh
brew install terraform openstackclient gh
uv sync
gh auth login
```

Put your NREC credentials in `~/.config/openstack/clouds.yaml` under the cloud name `nrec`, with `auth_url: https://api.nrec.no:5000/v3`, `region_name: osl` and the `dataporten` user and project domains. Keep the API password in `~/.config/openstack/secure.yaml` under the same cloud name. Terraform and `testbed up` both read that entry.

The cloud node accepts SSH and the Kubernetes API only from `management_source_cidrs`, which defaults to `129.240.0.0/16` and `193.157.0.0/16`. A machine outside this list must add its IP to the git-ignored `infra/terraform/terraform.tfvars` (full list, campus ranges included) and run `terraform -chdir=infra/terraform apply`, because SSH otherwise times out at the cloud node. Terraform refuses `0.0.0.0/0`.

```hcl
management_source_cidrs = ["129.240.0.0/16", "193.157.0.0/16", "198.51.100.7/32"]
```

## Commands

```sh
uv run testbed up # ! Only when nodes change or first time init
uv run testbed run experiments/exp-probe-partition.yaml
uv run testbed analyse results/<run-id>
```

`up` runs Terraform, writes the node addresses from OpenStack to `infra/ansible/inventory/exp.addresses.yaml`, runs Ansible and does the first deploy. You only need it when nodes change.

`run` deploys the pushed `HEAD` with the experiment's stack, checks the cluster, runs the experiment, copies the files to `results/<run-id>` and writes the report. It refuses to start on a dirty tree or a commit you have not pushed. With no path it lists `experiments/`.

`analyse` rebuilds the report from the local files, so it needs no cluster.

An experiment file is all a run needs:

```yaml
stack: edgemesh
repetitions: 5
baseline_seconds: 45
traffic: probe
fault: {kind: partition, node: exp-edge-2, hold_seconds: 30, recover_seconds: 60}
```

## One file per change

| You want to | You edit |
|---|---|
| Add or change an experiment, including its stack | `experiments/<name>.yaml` |
| Add, remove or resize nodes | `topology.yaml` |
| Change the Flux rules | `flux.yaml` |
| Bump any version | `versions.yaml` |
| Change what a stack deploys | the `platform` or `workloads` kustomization in `stacks/<stack>/` |
| Change a workload | its one manifest in `workloads/` |
| Change CloudCore or EdgeMesh settings | `platform/cloudcore.yaml` or `platform/edgemesh.yaml` |

## Rebuilding a workload image

`versions.yaml` pins `mgen` and `service_probe` to `sha-<commit>`, the commit the image was built from. `run` refuses a pin when `workloads/mgen` or `workloads/service-probe` changed after that commit.

1. Run `gh workflow run build-images.yaml --ref <branch>`.
2. Set the pin to `sha-` and the first 7 characters of the branch commit.
3. After a squash merge, the branch commit is gone from `main`, so a fresh clone cannot compare it. Pin the tag from the `build-images` run on `main` instead.

## Watching a run

```sh
ssh debian@<cloud-address> 'sudo k3s kubectl get node exp-edge-2 -w'
```

## Opening a console via a serial cable

Use [Screen](https://www.gnu.org/software/screen/):

`screen /dev/cu.usbserial-2120 115200`

At the prompt, check the release with `cat /etc/openwrt_release`.

Check the disks with `cat /proc/partitions`.

## Licence

MIT, see `LICENSE`. The artefacts this repository builds bundle software under
other licences; see `THIRD-PARTY.md`.
