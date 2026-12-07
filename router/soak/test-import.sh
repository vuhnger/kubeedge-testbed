#!/bin/sh
set -eu

soak_dir="$(cd "$(dirname "$0")" && pwd)"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' 0
run="${tmp_dir}/run with spaces"
db="${run}/soak.db"
mkdir -p "$run"
sqlite3 "${tmp_dir}/schema.db" < "${soak_dir}/schema.sql"

for host in edge-1 edge-2 edge-3; do
	mkdir -p "${run}/${host}"
	for table in link node process service wifi; do
		sqlite3 "${tmp_dir}/schema.db" "SELECT group_concat(name, ',') FROM (SELECT name FROM pragma_table_info('${table}') WHERE cid > 0 ORDER BY cid)" > "${run}/${host}/${table}.csv"
	done
	printf '%s\n' "1,${host},10.10.0.11,web:80,42" > "${run}/${host}/starts.csv"
	# A blank RTT is a lost ping, not zero.
	printf '%s\n' '2,10.5,10.10.0.12,' >> "${run}/${host}/link.csv"
	printf '%s\n' '2,10.5,-50,72.2,123456,400,12,9,,,,,30' >> "${run}/${host}/wifi.csv"
done

"${soak_dir}/import.sh" "$run" > /dev/null
[ "$(sqlite3 "$db" 'SELECT count(*) FROM starts')" = 3 ]
[ "$(sqlite3 "$db" 'SELECT count(*) FROM link WHERE rtt_ms IS NULL')" = 3 ]
[ "$(sqlite3 "$db" "SELECT rx_bitrate_mbit || ':' || tx_bytes FROM wifi WHERE host='edge-3'")" = '72.2:123456' ]
cp "$db" "${tmp_dir}/good.db"

wifi="${run}/edge-3/wifi.csv"
cp "$wifi" "${tmp_dir}/current.csv"
expect_rejected() {
	if "${soak_dir}/import.sh" "$run" > /dev/null 2> "${tmp_dir}/error"; then
		echo "expected import to reject $1" >&2
		exit 1
	fi
	grep -F "edge-3/wifi.csv:$2: $3" "${tmp_dir}/error" > /dev/null
	cmp "$db" "${tmp_dir}/good.db"
}

# Legacy header plus a current row can occur when a logger is upgraded in place.
printf '%s\n' 'time_s,uptime_s,signal_dbm,tx_bitrate_mbit,rx_bitrate_mbit,tx_retries,tx_failed,connected_time_s' > "$wifi"
tail -n 1 "${tmp_dir}/current.csv" >> "$wifi"
expect_rejected 'legacy header' 1 'unexpected CSV header'

# A same-width but reordered header must also be rejected.
sed '1s/tx_bytes,rx_bytes/rx_bytes,tx_bytes/' "${tmp_dir}/current.csv" > "$wifi"
expect_rejected 'reordered header' 1 'unexpected CSV header'

# A current header cannot make a legacy row safe.
cp "${tmp_dir}/current.csv" "$wifi"
printf '%s\n' '3,11.5,-50,0,72.2,0,0,31' >> "$wifi"
expect_rejected 'mixed row widths' 3 'expected 13 fields, found 8'

echo 'soak import tests passed'
