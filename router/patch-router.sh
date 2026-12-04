#!/bin/sh
set -eu

[ "$#" -ge 1 ] || { echo "usage: router/patch-router.sh [ssh options] <router>" >&2; exit 2; }

repo="$(cd "$(dirname "$0")/.." && pwd)"
release="$(yq '.openwrt.release' "${repo}/versions.yaml")"
package="iptables-mod-extra-$(yq '.openwrt.packages["iptables-mod-extra"]' "${repo}/versions.yaml").apk"

patch_dir="$(mktemp -d)"
trap 'rm -rf "${patch_dir}"' EXIT
mkdir -p "${patch_dir}/tmp" "${patch_dir}/etc" "${patch_dir}/usr/bin"
curl -sfL -o "${patch_dir}/tmp/iptables-mod-extra.apk" \
	"https://downloads.openwrt.org/releases/${release}/targets/x86/64/packages/${package}"
echo "$(yq '.openwrt.iptables_mod_extra_sha256' "${repo}/versions.yaml")  ${patch_dir}/tmp/iptables-mod-extra.apk" | shasum -a 256 -c > /dev/null
cp "${repo}/router/files/etc/dnsmasq.conf" "${patch_dir}/etc/dnsmasq.conf"
cp "${repo}/router/files/usr/bin/join-testbed" "${patch_dir}/usr/bin/join-testbed"

COPYFILE_DISABLE=1 tar -C "${patch_dir}" --uid 0 --gid 0 -cf - \
	tmp/iptables-mod-extra.apk etc/dnsmasq.conf usr/bin/join-testbed | ssh "$@" '
set -eu
tar -xf - -C /
apk add --no-network --allow-untrusted /tmp/iptables-mod-extra.apk
rm /tmp/iptables-mod-extra.apk
/etc/init.d/dnsmasq restart
'
