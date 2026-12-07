#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: router/soak/collect.sh <run name, for example 20261214>" >&2; exit 2; }

run="soak-$1"
data_dir="${HOME}/.local/share/kubeedge-testbed"
database="${data_dir}/${run}/soak.db"

for number in 1 2 3; do
	ssh -o StrictHostKeyChecking=accept-new -J root@127.0.0.1:2200 "root@10.10.0.1${number}" \
		'cd /root && tar -cz soak measure/edgecore.log log/pods' |
		ssh -p 2200 root@127.0.0.1 "mkdir -p ${run}/edge-${number} && tar -xz --strip-components 1 -C ${run}/edge-${number} && du -sh ${run}/edge-${number}"
done

mkdir -p "${data_dir}"
ssh -p 2200 root@127.0.0.1 "tar -cz ${run}" | tar -xz -C "${data_dir}"

rm -f "${database}"
sqlite3 "${database}" < "$(dirname "$0")/schema.sql"
for table in starts link node process service wifi; do
	for number in 1 2 3; do
		grep -v '^time_s' "${data_dir}/${run}/edge-${number}/${table}.csv" | sed "s/^/edge-${number},/"
	done | sqlite3 "${database}" ".import --csv /dev/stdin ${table}"
	for column in $(sqlite3 "${database}" "SELECT name FROM pragma_table_info('${table}')"); do
		sqlite3 "${database}" "UPDATE ${table} SET ${column} = NULL WHERE ${column} = ''"
	done
done
echo "${database}"
