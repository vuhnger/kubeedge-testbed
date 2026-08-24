# Third party software in the artefacts this repository builds

The MIT licence in `LICENSE` covers the code in this repository. The artefacts
the build produces bundle software owned by other people under other licences,
and redistributing an artefact carries that software's obligations rather than
this repository's.

## OpenWrt image, `images/openwrt`

The image is assembled by the OpenWrt ImageBuilder and contains the Linux
kernel, busybox, procd, dnsmasq, fw4 and the packages listed in
`images/openwrt/packages.txt`. These are GPL-2.0 and other licences chosen by
their authors. Publishing the image to Glance or handing it to anyone else means
the corresponding source must be available on request, which for an unmodified
ImageBuilder run is satisfied by the release the image was built from, recorded
as `openwrt.release` in `versions.yaml`.

## edgecore and keadm, baked into the OpenWrt image

KubeEdge, Apache-2.0, built from the tag recorded as `kubeedge.version` in
`versions.yaml`.

## MGEN, `workloads/mgen/image`

The Multi-Generator from the U.S. Naval Research Laboratory, built from the ref
recorded as `mgen.ref` in `versions.yaml`. See the licence in that source tree.

## Images pulled at runtime, not built here

CloudCore and the EdgeMesh agent (Apache-2.0), Postgres, Grafana and Eclipse
Mosquitto. Their licences are their own; nothing in this repository relicenses
them.
