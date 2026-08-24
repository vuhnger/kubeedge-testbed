# 2. GitOps with Flux and two overlays on one branch

Date: 2026-08-24

## Status

Accepted

## Context

Deployment must reach clusters on NREC. GitHub-hosted runners cannot reach the Kubernetes API
server there, because ingress is restricted to the networks the project administers from.
Staging and exp must run the same manifests, differing only in image version and cluster
configuration.

Branch-per-environment was considered. It reads well but the branches diverge, and
environment-specific configuration then has to survive merges.

## Decision

Flux runs in each cluster and pulls from `main`. `clusters/staging` and `clusters/exp` are the
entrypoints; `platform/overlays/<env>` and `workloads/overlays/<env>` are kustomize overlays on
shared bases. Promotion is a pull request that bumps `newTag` in the exp overlay.

CloudCore and EdgeMesh are HelmReleases whose charts come from GitRepository sources pinned to
upstream tags, because neither project publishes a Helm repository index.

## Consequences

No inbound access to NREC is needed and drift is corrected continuously. Promotion retags the
image staging verified rather than rebuilding it, so the digest that was measured is the digest
that ships. The staging gate is not yet automatic; see CONTEXT.md.
