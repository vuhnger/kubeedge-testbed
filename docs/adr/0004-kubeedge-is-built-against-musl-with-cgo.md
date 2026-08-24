# 4. KubeEdge is built against musl with cgo

Date: 2026-08-24

## Status

Accepted

## Context

The upstream KubeEdge release binaries do not run on OpenWrt. `keadm v1.23.1`
requires `/lib64/ld-linux-x86-64.so.2` and `libresolv.so.2`; OpenWrt ships only
`/lib/ld-musl-x86_64.so.1`, so the shell reports the binary as not found. This
was measured on an OpenWrt 25.12.5 x86_64 node, not inferred.

The obvious fix, `CGO_ENABLED=0`, produces a working static binary that starts
on OpenWrt but is useless: MetaManager stores cluster metadata through
`mattn/go-sqlite3`, which is a cgo binding. Without cgo it compiles to a stub
and EdgeCore fails with "go-sqlite3 requires cgo to work. This is a stub". That
local SQLite cache is exactly the mechanism this thesis measures when it asks
whether an edge node keeps working while disconnected, so losing it is not an
acceptable trade.

`keadm join` is also not usable: it downloads the upstream glibc release tarball
and would reintroduce the same problem on the node it is provisioning.

## Decision

CI builds `edgecore` and `keadm` from the pinned KubeEdge tag with
`CGO_ENABLED=1 CC=musl-gcc` and links them statically. The workflow fails unless
`file` reports the result as statically linked. The binaries are baked into the
OpenWrt image through the ImageBuilder overlay, so an edge node needs no network
access to become a cluster member.

Nodes are configured directly rather than through `keadm join`: EdgeCore's own
`--minconfig` output is templated with the CloudHub address and the join token,
and a procd init script supervises the process. OpenWrt has no systemd, and the
`containerd` package ships only a binary, so that gets a procd script too.

## Consequences

The same image works on an NREC instance and on a physical router, offline. The
cost is that the testbed no longer tracks upstream release artifacts: every
KubeEdge bump is a rebuild, and a change in KubeEdge's cgo dependencies could
break the musl build. The workflow's static-linkage assertion is what turns that
into a red build rather than a node that silently loses its cache.

The glibc incompatibility and the cgo dependency are findings for RQ4, which
asks which operational limitations appear when running KubeEdge on OpenWrt-class
nodes.
