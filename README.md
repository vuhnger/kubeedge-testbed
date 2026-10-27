# KubeEdge testbed

Testbed for measuring service connectivity, recovery and resource overhead of KubeEdge and
EdgeMesh on OpenWrt-class edge nodes under repeated network partitions.

## Daily loop

```sh
uv sync
uv run pytest -q
uv run testbed generate     # after editing any topology file
uv run testbed check        # what CI enforces
```

## Deployment flow

1. Push to `main`. CI builds all packages to GHCR (GitHub Container Registry) and commits a bump of the staging overlay version to the new `sha-` tag.
2. Flux, which runs on NREC, reconciles the staging cluster and runs the service-connectivity smoke job.
3. release-please keeps a release PR open. **Merging this PR deploys a new version to NREC**.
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

Terraform state is local and gitignored.

## Auto-generated files

The following files are auto-generated and should not be edited by hand:

- `version.txt` holds the version release-please manages.

These files are auto-generated from changes to the topology file:

- `infra/terraform/envs/*/topology.auto.tfvars.json`
- `infra/ansible/inventory/*.static.yaml`
- `platform/overlays/*/cloudcore-values.yaml`
- `workloads/overlays/*/generated/`

## Licence

MIT, see `LICENSE`. The artefacts this repository builds bundle software under
other licences; see `THIRD-PARTY.md`.
