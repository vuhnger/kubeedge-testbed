#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: router/soak/collect.sh <run name, for example 20261214>" >&2; exit 2; }

run="soak-$1"
data_dir="${HOME}/.local/share/kubeedge-testbed"

for number in 1 2 3; do
	ssh -o StrictHostKeyChecking=accept-new -J root@127.0.0.1:2200 "root@10.10.0.1${number}" \
		'cd /root && tar -cz soak measure/edgecore.log log/pods' |
		ssh -p 2200 root@127.0.0.1 "mkdir -p ${run}/edge-${number} && tar -xz --strip-components 1 -C ${run}/edge-${number} && du -sh ${run}/edge-${number}"
done

mkdir -p "${data_dir}"
ssh -p 2200 root@127.0.0.1 "tar -cz ${run}" | tar -xz -C "${data_dir}"

exec "$(dirname "$0")/import.sh" "${data_dir}/${run}"
