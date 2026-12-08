import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from collect import check_database_integrity, merge_databases


def write_database(database: Path, statements: list[str]) -> None:
    with closing(sqlite3.connect(database)) as connection:
        for statement in statements:
            connection.execute(statement)
        connection.commit()


def read_rows(database: Path, query: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute(query).fetchall()


class MergeDatabasesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.edge_1 = self.directory / "edge-1.db"
        self.edge_2 = self.directory / "edge-2.db"
        self.merged = self.directory / "metrics.db"
        write_database(
            self.edge_1,
            [
                'CREATE TABLE "ping"("timestamp" TIMESTAMP, "host" TEXT, "url" TEXT, "packets_received" INT)',
                "INSERT INTO ping VALUES ('2026-12-08 21:05:52+00:00', 'edge-1', '10.10.0.12', 0)",
            ],
        )
        write_database(
            self.edge_2,
            [
                'CREATE TABLE "ping"("timestamp" TIMESTAMP, "host" TEXT, "average_response_ms" DOUBLE, "url" TEXT, '
                '"packets_received" INT)',
                "INSERT INTO ping VALUES ('2026-12-08 21:05:52+00:00', 'edge-2', 1.5, '10.10.0.11', 1)",
                'CREATE TABLE "wifi"("timestamp" TIMESTAMP, "host" TEXT, "signal_dbm" INT)',
                "INSERT INTO wifi VALUES ('2026-12-08 21:05:50+00:00', 'edge-2', -14)",
            ],
        )

    def test_keeps_rows_of_every_router_with_the_columns_of_all(self) -> None:
        merge_databases([self.edge_1, self.edge_2], self.merged)

        self.assertEqual(
            read_rows(self.merged, "SELECT host, url, packets_received, average_response_ms FROM ping ORDER BY host"),
            [("edge-1", "10.10.0.12", 0, None), ("edge-2", "10.10.0.11", 1, 1.5)],
        )
        self.assertEqual(read_rows(self.merged, "SELECT host, signal_dbm FROM wifi"), [("edge-2", -14)])

    def test_keeps_declared_column_types(self) -> None:
        merge_databases([self.edge_1, self.edge_2], self.merged)

        self.assertEqual(
            read_rows(self.merged, "SELECT name, type FROM pragma_table_info('ping') ORDER BY name"),
            [
                ("average_response_ms", "DOUBLE"),
                ("host", "TEXT"),
                ("packets_received", "INT"),
                ("timestamp", "TIMESTAMP"),
                ("url", "TEXT"),
            ],
        )

    def test_replaces_an_earlier_merge(self) -> None:
        merge_databases([self.edge_1, self.edge_2], self.merged)
        merge_databases([self.edge_1, self.edge_2], self.merged)

        self.assertEqual(read_rows(self.merged, "SELECT COUNT(*) FROM ping"), [(2,)])

    def test_keeps_an_earlier_merge_when_a_router_database_cannot_be_read(self) -> None:
        merge_databases([self.edge_1, self.edge_2], self.merged)
        self.edge_2.write_bytes(b"connect to host 10.10.0.12 port 22: No route to host")

        with self.assertRaises(sqlite3.DatabaseError):
            merge_databases([self.edge_1, self.edge_2], self.merged)

        self.assertEqual(read_rows(self.merged, "SELECT COUNT(*) FROM ping"), [(2,)])


class CheckDatabaseIntegrityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_accepts_a_whole_database(self) -> None:
        database = self.directory / "edge-1.db"
        write_database(database, ['CREATE TABLE "cpu"("timestamp" TIMESTAMP)'])

        check_database_integrity(database)

    def test_rejects_a_cut_off_database(self) -> None:
        whole = self.directory / "whole.db"
        write_database(
            whole,
            ['CREATE TABLE "cpu"("timestamp" TIMESTAMP, "host" TEXT)']
            + [f"INSERT INTO cpu VALUES ('2026-12-08 21:05:52+00:00', 'edge-{row}')" for row in range(2000)],
        )
        cut_off = self.directory / "cut-off.db"
        cut_off.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])

        with self.assertRaises(sqlite3.DatabaseError):
            check_database_integrity(cut_off)

    def test_rejects_a_file_that_is_no_database(self) -> None:
        error_text = self.directory / "edge-1.db"
        error_text.write_bytes(b"connect to host 10.10.0.11 port 22: No route to host")

        with self.assertRaises(sqlite3.DatabaseError):
            check_database_integrity(error_text)


if __name__ == "__main__":
    unittest.main()
