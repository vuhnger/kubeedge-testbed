#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: router/soak/import.sh <collected run directory>" >&2; exit 2; }

run_dir="$1"
database="${run_dir}/soak.db"
tmp_dir="$(mktemp -d "${run_dir}/.soak-import.XXXXXX")"
trap 'rm -rf "$tmp_dir"' 0
trap 'exit 1' HUP INT TERM
tmp_db="${tmp_dir}/soak.db"
staged_csv="${tmp_dir}/rows.csv"

sqlite3 -bail "$tmp_db" < "$(dirname "$0")/schema.sql"
for table in starts link node process service wifi; do
	# The SQLite schema owns the field names and order; host is added here.
	header="$(sqlite3 -bail "$tmp_db" "SELECT group_concat(name, ',') FROM (SELECT name FROM pragma_table_info('${table}') WHERE cid > 0 ORDER BY cid)")"
	has_header=1
	[ "$table" != starts ] || has_header=0
	: > "$staged_csv"
	for number in 1 2 3; do
		host="edge-${number}"
		file="${run_dir}/${host}/${table}.csv"
		# The router logger emits plain, unquoted comma-delimited fields.
		awk -F, -v expected="$header" -v has_header="$has_header" -v host="$host" '
			BEGIN { width = split(expected, fields, ",") }
			function fail(reason) {
				printf "%s:%d: %s; check the logger version and separate old runs before importing\n", FILENAME, FNR, reason > "/dev/stderr"
				failed = 1
				exit 1
			}
			FNR == 1 && has_header {
				if ($0 != expected)
					fail("unexpected CSV header (expected " expected ")")
				next
			}
			NF != width { fail("expected " width " fields, found " NF) }
			$1 !~ /^[0-9]+$/ { fail("invalid sample timestamp") }
			{ print host "," $0 }
			END { if (!failed && NR == 0) fail("empty CSV file") }
		' "$file" >> "$staged_csv"
	done
	# Stdin avoids SQLite dot-command quoting issues with paths containing spaces.
	sqlite3 -bail "$tmp_db" ".import --csv /dev/stdin ${table}" < "$staged_csv"
	for column in $(sqlite3 -bail "$tmp_db" "SELECT name FROM pragma_table_info('${table}')"); do
		sqlite3 -bail "$tmp_db" "UPDATE ${table} SET ${column} = NULL WHERE ${column} = ''"
	done
done

mv -f "$tmp_db" "$database"
echo "$database"
