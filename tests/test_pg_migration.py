"""Local verification tests for the PostgreSQL metadata schema & migration adapter.

No live RDS required — verifies:
- Schema parity between SQLite metadata tables and scripts/init_reconciliation_pg.sql
- Safe `?` -> `%s` placeholder translation (ignores `?` inside quoted literals)
- FK-ordered snapshot extraction from a real temporary SQLite metadata database

Usage:
    python -m unittest tests/test_pg_migration.py -v
"""

import os
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.db import metadata_db  # noqa: E402
from app.db.pg_adapter import (  # noqa: E402
    MIGRATION_TABLE_ORDER,
    PgCompatConnection,
    export_sqlite_metadata_snapshot,
    load_pg_schema_sql,
    sqlite_qmarks_to_pg_placeholders,
)


class _FakePgCursor:
    def __init__(self):
        self.executed = []
        self.description = [("id",), ("name",)]
        self.rowcount = 1
        self._next_rows = [(42, "alice")]

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if "RETURNING id" in sql:
            self.description = [("id",)]
            self._next_rows = [(42,)]
        else:
            self.description = [("id",), ("name",)]
            self._next_rows = [(42, "alice")]

    def executemany(self, sql, seq):
        self.executed.append((sql, list(seq)))

    def fetchone(self):
        return self._next_rows[0] if self._next_rows else None

    def fetchall(self):
        return list(self._next_rows)

    def close(self):
        pass


class _FakePgConn:
    def __init__(self):
        self.cur = _FakePgCursor()
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


class TestPgMigrationPrep(unittest.TestCase):
    def test_pg_schema_covers_all_sqlite_tables(self):
        pg_sql = load_pg_schema_sql()
        pg_tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", pg_sql))

        with tempfile.TemporaryDirectory(prefix="aidb_pg_parity_") as tmp:
            db_path = os.path.join(tmp, "meta.db")
            with patch.object(metadata_db, "DB_PATH", db_path):
                metadata_db.init_metadata_db()
            conn = sqlite3.connect(db_path)
            try:
                cur = conn.cursor()
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
                sqlite_tables = {r[0] for r in cur.fetchall()}
            finally:
                conn.close()

            missing = sqlite_tables - pg_tables
            self.assertEqual(missing, set(), f"Tables missing from PG DDL: {missing}")

            # Verify FK-ordered snapshot export captures expected tables
            snap = export_sqlite_metadata_snapshot(db_path)
            for tbl in MIGRATION_TABLE_ORDER:
                self.assertIn(tbl, snap)

    def test_placeholder_conversion_respects_quotes(self):
        sql = "SELECT * FROM t WHERE a = ? AND note = 'why?' AND b = ?"
        self.assertEqual(
            sqlite_qmarks_to_pg_placeholders(sql),
            "SELECT * FROM t WHERE a = %s AND note = 'why?' AND b = %s",
        )

    def test_pg_compat_adapter_rewrites_insert_returning_and_row_access(self):
        fake = _FakePgConn()
        compat = PgCompatConnection(fake)
        cur = compat.cursor()
        cur.execute("INSERT INTO users (username) VALUES (?)", ("alice",))
        self.assertEqual(cur.lastrowid, 42)
        sql_sent, params_sent = fake.cur.executed[0]
        self.assertTrue(sql_sent.endswith("RETURNING id"))
        self.assertEqual(sql_sent.count("%s"), 1)
        self.assertEqual(params_sent, ("alice",))

        cur.execute("SELECT id, name FROM users WHERE id = ?", (42,))
        row = cur.fetchone()
        self.assertEqual(row[0], 42)
        self.assertEqual(row["name"], "alice")
        compat.commit()
        self.assertTrue(fake.committed)

    def test_backend_dockerfile_copies_pg_migration_sql(self):
        dockerfile = os.path.join(REPO_ROOT, "backend", "Dockerfile")
        with open(dockerfile, "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("scripts/init_reconciliation_pg.sql", text)


if __name__ == "__main__":
    unittest.main()
