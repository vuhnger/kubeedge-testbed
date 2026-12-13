#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: results/collect-soak.sh <run folder>" >&2; exit 2; }

run_dir=$1
cloud=root@100.75.126.113
seconds_since_last_ping_when_stopped=60

on_router() {
	ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -J "${cloud}" "root@10.10.0.1$1" "$2"
}

for number in 1 2 3; do
	last_ping_s=$(on_router "${number}" 'tail -1 /root/soak/link.csv' | cut -d, -f1)
	if [ $(($(date +%s) - last_ping_s)) -lt "${seconds_since_last_ping_when_stopped}" ]; then
		echo "edge-${number} is still logging, so the run has not ended" >&2
		exit 1
	fi
done

for number in 1 2 3; do
	router_dir="${run_dir}/edge-${number}"
	mkdir -p "${router_dir}"
	on_router "${number}" 'cd /root && tar -c soak measure/edgecore.log log/pods' | tar -x --strip-components 1 -C "${router_dir}"
	on_router "${number}" logread > "${router_dir}/logread.txt"
	on_router "${number}" 'grep -m1 "model name" /proc/cpuinfo; grep MemTotal /proc/meminfo; cat /sys/class/dmi/id/bios_vendor /sys/class/dmi/id/bios_version /sys/class/dmi/id/bios_date' > "${router_dir}/hardware.txt"
	du -sh "${router_dir}"
done
