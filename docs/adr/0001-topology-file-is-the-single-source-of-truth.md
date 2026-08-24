# 1. The topology file is the single source of truth

Date: 2026-08-24

## Status

Accepted

## Context

Five consumers need the node list: Terraform, Ansible, the CloudCore Helm values, the workload
ConfigMap and the experiment orchestrator. Written by hand, each keeps its own copy. A node
renamed in one place and not the others produces an experiment that runs but measures the wrong
thing, and the failure is silent.

## Decision

`topology/<environment>.yaml` describes the environment. `tools/testbed` generates every derived
artifact from it. Generated files carry a marker and are never edited by hand. CI runs
`uv run testbed check`, which regenerates in memory and fails when the committed files differ.

A node is described abstractly: name, role, OS, labels, interfaces, resource ceiling. Only the
`placement` block is provider-specific, and only the provisioner for that provider reads it.

## Consequences

Adding a node is one edit plus `make generate`. Forgetting to regenerate is a red build, not a
wrong measurement. The cost is that the generator has to be extended whenever a new consumer
needs node data, which is the intended chokepoint.
