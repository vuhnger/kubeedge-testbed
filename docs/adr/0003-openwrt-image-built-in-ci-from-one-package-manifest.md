# 3. The OpenWrt image is built in CI from one package manifest

Date: 2026-08-24

## Status

Accepted

## Context

Edge nodes run OpenWrt, first as NREC instances and later on physical x86_64 routers with 4 GB
RAM. OpenWrt has no cloud-init, so an SSH key and the network configuration have to be part of
the image. Installing packages with `opkg` after boot makes the node depend on when it was
provisioned and on a mirror being up, which undermines reproducibility.

## Decision

`images/openwrt/build.sh` downloads a checksum-verified ImageBuilder at the release pinned in
`versions.yaml` and builds from `packages.txt` plus the `files/` overlay. `--variant nrec-vm`
converts the result to qcow2 for NREC; `--variant router` keeps the flashable image. Both come
from the same package manifest and the same overlay.

## Consequences

VM and router run bit-identical software. Adding a package is one line and a rebuild. The build
needs Linux, so it does not run on the development Mac; CI is the only supported path.

Note that in OpenWrt 25.12 the netem scheduler package is `kmod-netem`, not `kmod-sched-netem`
as the thesis text currently states.
