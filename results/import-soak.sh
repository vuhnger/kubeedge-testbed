#!/bin/sh
set -eu

[ "$#" -eq 1 ] || { echo "usage: results/import-soak.sh <collected run directory>" >&2; exit 2; }

run_dir="$1"
database="${run_dir}/soak.db"
tmp_dir="$(mktemp -d "${run_dir}/.soak-import.XXXXXX")"
trap 'rm -rf "$tmp_dir"' 0
trap 'exit 1' HUP INT TERM
tmp_db="${tmp_dir}/soak.db"
staged_csv="${tmp_dir}/rows.csv"

sqlite3 -bail "$tmp_db" < "$(dirname "$0")/soak-schema.sql"
for table in starts link node process service wifi; do
	header="$(sqlite3 -bail "$tmp_db" "SELECT group_concat(name, ',') FROM (SELECT name FROM pragma_table_info('${table}') WHERE cid > 0 ORDER BY cid)")"
	numeric_fields="$(sqlite3 -bail "$tmp_db" "SELECT group_concat(cid, ',') FROM pragma_table_info('${table}') WHERE cid > 0 AND type IN ('INTEGER', 'REAL')")"
	has_header=1
	[ "$table" != starts ] || has_header=0
	: > "$staged_csv"
	for number in 1 2 3; do
		host="edge-${number}"
		file="${run_dir}/${host}/${table}.csv"
		awk -F, -v expected="$header" -v numeric_fields="$numeric_fields" -v has_header="$has_header" -v host="$host" '
			BEGIN {
				width = split(expected, fields, ",")
				numeric_count = split(numeric_fields, numeric, ",")
			}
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
			NF == width - 1 && $NF == "" { $0 = $0 "," }
			NF != width { fail("expected " width " fields, found " NF) }
			$1 !~ /^[0-9]+$/ { fail("invalid sample timestamp") }
			{
				for (i = 1; i <= numeric_count; i++)
					if ($numeric[i] != "" && $numeric[i] !~ /^-?[0-9]+(\.[0-9]+)?$/)
						fail("field " fields[numeric[i]] " is not a number")
			}
			{ print host "," $0 }
			END { if (!failed && NR == 0) fail("empty CSV file") }
		' "$file" >> "$staged_csv"
	done
	sqlite3 -bail "$tmp_db" ".import --csv /dev/stdin ${table}" < "$staged_csv"
	blank_to_null="$(sqlite3 -bail "$tmp_db" "SELECT 'UPDATE ${table} SET ' || group_concat(name || ' = NULLIF(' || name || ', ' || quote('') || ')', ', ') || ' WHERE ' || group_concat(name || ' = ' || quote(''), ' OR ') FROM pragma_table_info('${table}')")"
	sqlite3 -bail "$tmp_db" "$blank_to_null"
done

mv -f "$tmp_db" "$database"
echo "$database"
