"""Lightweight PostgreSQL connection adapter & SQLite->Postgres migration helpers.

Allows `metadata_db` to target private RDS PostgreSQL when
`METADATA_DB_BACKEND=postgres` and `METADATA_DATABASE_URL` is set, while
keeping SQLite as the zero-setup local/CI backend.
"""

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

PG_SCHEMA_SQL_PATH = Path(__file__).resolve().parents[2] / "scripts" / "init_reconciliation_pg.sql"

MIGRATION_TABLE_ORDER = [
    "users",
    "query_logs",
    "saved_reports",
    "favorites",
    "user_connections",
    "security_events",
    "datasets",
    "dataset_versions",
    "dataset_rows",
    "cleaning_recipes",
    "recipe_runs",
    "reconciliation_runs",
    "reconciliation_allocations",
    "reconciliation_exceptions",
    "review_decisions",
    "reconciliation_reports",
]

# Tables with integer SERIAL PRIMARY KEY where callers expect `cur.lastrowid`
_SERIAL_ID_TABLES = {"users", "query_logs", "saved_reports", "favorites", "security_events"}
_INSERT_RE = re.compile(r"^\s*INSERT\s+INTO\s+(\w+)\b", re.IGNORECASE)


def sqlite_qmarks_to_pg_placeholders(sql: str) -> str:
    """Convert SQLite `?` positional placeholders outside single-quoted literals to `%s`."""
    out = []
    in_quote = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < len(sql) and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _rewrite_for_pg(sql: str) -> tuple[str, bool]:
    """Translate SQLite query dialect quirks to PostgreSQL.

    Returns (rewritten_sql, expects_returning_id).
    """
    converted = sqlite_qmarks_to_pg_placeholders(sql).strip()
    # SQLite boolean integer literal compatibility for users.is_admin
    converted = re.sub(r"\bWHERE\s+is_admin\s*=\s*1\b", "WHERE is_admin = TRUE", converted, flags=re.IGNORECASE)

    expects_id = False
    m = _INSERT_RE.match(converted)
    if m and m.group(1).lower() in _SERIAL_ID_TABLES and "RETURNING" not in converted.upper():
        converted = converted.rstrip(";") + " RETURNING id"
        expects_id = True
    return converted, expects_id


class _RowDict:
    """Minimal sqlite3.Row-compatible wrapper supporting both row['col'] and row[0]."""

    def __init__(self, columns: list[str], values: tuple[Any, ...]):
        self._values = tuple(values)
        self._map = dict(zip(columns, values))

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._map[key]

    def keys(self):
        return self._map.keys()

    def get(self, key, default=None):
        return self._map.get(key, default)


class PgCompatCursor:
    """Wraps a DB-API 2.0 PostgreSQL cursor to expose SQLite-compatible API."""

    def __init__(self, raw_cursor):
        self._cur = raw_cursor
        self.lastrowid: Optional[int] = None

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description

    def _wrap_row(self, row):
        if row is None or not self._cur.description:
            return row
        cols = [d[0] for d in self._cur.description]
        return _RowDict(cols, row)

    def execute(self, sql: str, params=()):
        rewritten, expects_id = _rewrite_for_pg(sql)
        if params:
            self._cur.execute(rewritten, params)
        else:
            self._cur.execute(rewritten)
        if expects_id:
            row = self._cur.fetchone()
            self.lastrowid = row[0] if row is not None else None
        return self

    def executemany(self, sql: str, seq_of_params):
        converted = sqlite_qmarks_to_pg_placeholders(sql)
        self._cur.executemany(converted, seq_of_params)
        return self

    def fetchone(self):
        return self._wrap_row(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap_row(r) for r in self._cur.fetchall()]

    def close(self):
        self._cur.close()


class PgCompatConnection:
    """Wraps a DB-API 2.0 PostgreSQL connection to match metadata_db expectations."""

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def cursor(self) -> PgCompatCursor:
        return PgCompatCursor(self._conn.cursor())

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def load_pg_schema_sql() -> str:
    return PG_SCHEMA_SQL_PATH.read_text(encoding="utf-8")


def export_sqlite_metadata_snapshot(sqlite_path: str) -> dict[str, list[dict[str, Any]]]:
    """Read all metadata tables from SQLite in FK-safe order for migration/verification."""
    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    snapshot: dict[str, list[dict[str, Any]]] = {}
    try:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing = {row[0] for row in cur.fetchall()}
        for table in MIGRATION_TABLE_ORDER:
            if table not in existing:
                snapshot[table] = []
                continue
            cur.execute(f'SELECT * FROM "{table}"')
            snapshot[table] = [dict(r) for r in cur.fetchall()]
        return snapshot
    finally:
        cur.close()
        conn.close()


def apply_pg_schema(pg_conn) -> None:
    """Execute scripts/init_reconciliation_pg.sql idempotently on a PostgreSQL connection."""
    sql = load_pg_schema_sql()
    raw = pg_conn._conn if isinstance(pg_conn, PgCompatConnection) else pg_conn
    cur = raw.cursor()
    try:
        cur.execute(sql)
        raw.commit()
    finally:
        cur.close()


def get_metadata_backend() -> str:
    return os.environ.get("METADATA_DB_BACKEND", "sqlite").strip().lower()


def open_postgres_metadata_connection() -> PgCompatConnection:
    url = os.environ.get("METADATA_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("METADATA_DATABASE_URL must be set when METADATA_DB_BACKEND=postgres.")
    import psycopg2  # lazy import so local SQLite tests stay lightweight

    return PgCompatConnection(psycopg2.connect(url))
