#!/bin/sh
set -eu

repo="$(cd "$(dirname "$0")/../.." && pwd)"
install_dir="$(mktemp -d)"
trap 'rm -rf "${install_dir}"' EXIT

mkdir -p "${install_dir}/usr/bin" "${install_dir}/etc/telegraf" "${install_dir}/etc/init.d"
"${repo}/router/metrics/build.sh" "${install_dir}/usr/bin/telegraf"
cp "${repo}/router/metrics/telegraf.conf" "${install_dir}/etc/telegraf/telegraf.conf"
cp "${repo}/router/metrics/telegraf.init" "${install_dir}/etc/init.d/telegraf"

for number in 1 2 3; do
	COPYFILE_DISABLE=1 tar -C "${install_dir}" --uid 0 --gid 0 -czf - \
		usr/bin/telegraf etc/telegraf/telegraf.conf etc/init.d/telegraf |
		ssh -o StrictHostKeyChecking=accept-new -J root@127.0.0.1:2200 "root@10.10.0.1${number}" '
set -eu
if [ -x /etc/init.d/soak ]; then
	/etc/init.d/soak disable
	/etc/init.d/soak stop
fi
tar -xzf - -C /
touch /tmp/telegraf-installed
/etc/init.d/telegraf enable
/etc/init.d/telegraf restart
sample="$(telegraf --config /etc/telegraf/telegraf.conf --test 2>&1 || true)"
if echo "${sample}" | grep -q " E! "; then
	echo "${sample}" | grep " E! " >&2
	exit 1
fi
echo "${sample}" | grep -E "^> (ping|http_response|wifi)"
sleep 20
pidof telegraf > /dev/null || { logread -e telegraf | tail -n 20 >&2; exit 1; }
[ /root/metrics/metrics.db -nt /tmp/telegraf-installed ] || { echo "telegraf wrote no samples" >&2; exit 1; }
'
done
