#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: router/soak/start.sh <end time, for example 2026-12-07T06:00:00Z>" >&2; exit 2; }

soak_dir="$(cd "$(dirname "$0")" && pwd)"
end_time="$(ssh -p 2200 root@127.0.0.1 "date -u -d '$1' +%s")"
service="$(ssh -p 2200 root@127.0.0.1 "kubectl get service web -o jsonpath='{.spec.clusterIP}:{.spec.ports[0].port}'")"

for number in 1 2 3; do
	ssh -o StrictHostKeyChecking=accept-new -J root@127.0.0.1:2200 "root@10.10.0.1${number}" "
set -eu
cat > /usr/bin/soak
chmod +x /usr/bin/soak
cat > /etc/init.d/soak <<EOF
#!/bin/sh /etc/rc.common

START=99
USE_PROCD=1

start_service() {
	procd_open_instance
	procd_set_param command /usr/bin/soak ${service} ${end_time}
	procd_set_param respawn 3600 5 0
	procd_close_instance
}
EOF
chmod +x /etc/init.d/soak
/etc/init.d/soak enable
/etc/init.d/soak restart
" < "${soak_dir}/soak"
done
