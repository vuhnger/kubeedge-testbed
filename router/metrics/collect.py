#!/usr/bin/env python3
import argparse
import sqlite3
import subprocess
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

DATA_DIR = Path.home() / ".local/share/kubeedge-testbed"
JUMP_HOST = "root@127.0.0.1:2200"
ROUTER_NUMBERS = (1, 2, 3)
PRINT_DATABASE_COPY = """
set -u
trap '/etc/init.d/telegraf start' EXIT
trap 'exit 1' HUP INT TERM
/etc/init.d/telegraf stop
while pidof telegraf > /dev/null; do sleep 1; done
cp /root/metrics/metrics.db /root/metrics/copy.db || exit 1
/etc/init.d/telegraf start || exit 1
trap - EXIT
cat /root/metrics/copy.db && rm /root/metrics/copy.db
"""
PRINT_LOG_ARCHIVE = "tar -cz -C /root measure/edgecore.log log/pods"


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_ssh_command(number: int, script: str) -> list[str]:
    return ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-J", JUMP_HOST, f"root@10.10.0.1{number}", script]


def fetch_router_database(number: int, router_database: Path) -> None:
    with router_database.open("wb") as output:
        subprocess.run(build_ssh_command(number, PRINT_DATABASE_COPY), stdout=output, check=True)


def fetch_router_logs(number: int, log_dir: Path) -> None:
    log_dir.mkdir(exist_ok=True)
    with subprocess.Popen(build_ssh_command(number, PRINT_LOG_ARCHIVE), stdout=subprocess.PIPE) as archive:
        subprocess.run(["tar", "-xz", "-C", str(log_dir)], stdin=archive.stdout, check=True)
    if archive.returncode != 0:
        raise subprocess.CalledProcessError(archive.returncode, archive.args)


def check_database_integrity(database: Path) -> None:
    with closing(sqlite3.connect(f"{database.absolute().as_uri()}?mode=ro", uri=True)) as connection:
        (result,) = connection.execute("PRAGMA integrity_check").fetchone()
    if result != "ok":
        raise sqlite3.DatabaseError(f"{database}: {result}")


def append_router_table(merged: sqlite3.Connection, table: str) -> None:
    quoted_table = quote_identifier(table)
    router_columns = {
        name: declared_type
        for _, name, declared_type, *_ in merged.execute(f"PRAGMA router.table_info({quoted_table})")
    }
    merged_columns = {name for _, name, *_ in merged.execute(f"PRAGMA main.table_info({quoted_table})")}
    definitions = {name: f"{quote_identifier(name)} {declared_type}" for name, declared_type in router_columns.items()}
    if merged_columns:
        for name in router_columns:
            if name not in merged_columns:
                merged.execute(f"ALTER TABLE main.{quoted_table} ADD COLUMN {definitions[name]}")
    else:
        merged.execute(f"CREATE TABLE main.{quoted_table} ({', '.join(definitions.values())})")
    names = ", ".join(quote_identifier(name) for name in router_columns)
    merged.execute(f"INSERT INTO main.{quoted_table} ({names}) SELECT {names} FROM router.{quoted_table}")


def merge_databases(router_databases: Iterable[Path], merged_database: Path) -> None:
    partial_database = merged_database.with_name(f"{merged_database.name}.partial")
    partial_database.unlink(missing_ok=True)
    with closing(sqlite3.connect(partial_database)) as merged:
        for router_database in router_databases:
            merged.execute("ATTACH DATABASE ? AS router", (str(router_database),))
            tables = [name for (name,) in merged.execute("SELECT name FROM router.sqlite_master WHERE type = 'table'")]
            for table in tables:
                append_router_table(merged, table)
            merged.commit()
            merged.execute("DETACH DATABASE router")
    partial_database.replace(merged_database)


def main() -> None:
    parser = argparse.ArgumentParser(description="Copy the metrics database of each router and merge them into one.")
    parser.add_argument("name", help="name of the collection, for example 20261214")
    collection_dir = DATA_DIR / f"metrics-{parser.parse_args().name}"
    collection_dir.mkdir(parents=True, exist_ok=True)
    router_databases = []
    for number in ROUTER_NUMBERS:
        router_database = collection_dir / f"edge-{number}.db"
        fetch_router_database(number, router_database)
        check_database_integrity(router_database)
        router_databases.append(router_database)
    merged_database = collection_dir / "metrics.db"
    merge_databases(router_databases, merged_database)
    print(merged_database)
    for number in ROUTER_NUMBERS:
        fetch_router_logs(number, collection_dir / f"edge-{number}")


if __name__ == "__main__":
    main()
