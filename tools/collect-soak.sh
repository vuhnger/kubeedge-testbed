#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: tools/collect-soak.sh <run folder>" >&2; exit 2; }

run_dir=$1
cloud=root@${TESTBED_CLOUD:?set TESTBED_CLOUD to the Tailscale address of the Pi}

on_router() {
	ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o StrictHostKeyChecking=accept-new \
		-o "ProxyCommand=ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -W %h:%p ${cloud}" \
		"root@10.10.0.1$1" "$2"
}

for number in 1 2 3; do
	logger_state=$(on_router "${number}" 'if pgrep -f "/usr/bin/[s]oak" > /dev/null; then echo running; else echo stopped; fi')
	if [ "${logger_state}" != stopped ]; then
		echo "the soak logger on edge-${number} is ${logger_state:-unknown}, so the run has not ended" >&2
		exit 1
	fi
done

mkdir -p "${run_dir}"
lock_dir="${run_dir}/.collecting"
if ! mkdir "${lock_dir}" 2>/dev/null; then
	echo "another collection is writing to ${run_dir}; if none is running, remove ${lock_dir}" >&2
	exit 1
fi
trap 'rmdir "${lock_dir}"' EXIT
trap 'exit 1' HUP INT TERM

for number in 1 2 3; do
	router_dir="${run_dir}/edge-${number}"
	staging_dir="${router_dir}.partial"
	if [ -e "${router_dir}" ]; then
		echo "edge-${number} was collected already"
		continue
	fi
	rm -rf "${staging_dir}"
	mkdir -p "${staging_dir}"
	on_router "${number}" 'cd /root && tar -c soak log/pods' > "${staging_dir}/router.tar"
	tar -x --strip-components 1 -f "${staging_dir}/router.tar" -C "${staging_dir}"
	rm "${staging_dir}/router.tar"
	run_start_bytes=$(sed -n 2p "${staging_dir}/service.csv" | cut -d, -f9)
	log_bytes=$(on_router "${number}" 'wc -c < /root/measure/edgecore.log')
	case "${log_bytes}" in
	'' | *[!0-9]*)
		echo "edge-${number} reported a log size that is not a number" >&2
		exit 1
		;;
	esac
	case "${run_start_bytes}" in
	'' | *[!0-9]*) run_start_bytes=0 ;;
	esac
	if [ "${#run_start_bytes}" -gt "${#log_bytes}" ] || [ "${run_start_bytes}" -gt "${log_bytes}" ]; then
		run_start_bytes=0
	fi
	on_router "${number}" "tail -c +$((run_start_bytes + 1)) /root/measure/edgecore.log" > "${staging_dir}/edgecore.log"
	on_router "${number}" logread > "${staging_dir}/logread.txt"
	on_router "${number}" 'grep -m1 "model name" /proc/cpuinfo; grep MemTotal /proc/meminfo; cat /sys/class/dmi/id/bios_vendor /sys/class/dmi/id/bios_version /sys/class/dmi/id/bios_date' > "${staging_dir}/hardware.txt"
	mv "${staging_dir}" "${router_dir}"
	du -sh "${router_dir}"
done
