#!/bin/sh
set -eu

for number in 1 2 3; do
	ssh -o StrictHostKeyChecking=accept-new -J root@127.0.0.1:2200 "root@10.10.0.1${number}" \
		'cp /tmp/measure/edgecore.log /root/soak/edgecore.log && tar -cz -C /root soak' |
		ssh -p 2200 root@127.0.0.1 "mkdir -p soak/edge-${number} && tar -xz --strip-components 1 -C soak/edge-${number} && du -sh soak/edge-${number}"
done
