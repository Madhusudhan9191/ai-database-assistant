import threading
import psycopg2
from psycopg2 import pool as pg_pool

from app.db.connection_store import active_connection

# ── Per-key PostgreSQL connection pool registry ────────────────────────────
# Maps a connection-param tuple → ThreadedConnectionPool.
# A new pool is created the first time a unique (host, port, db, user, pw)
# combination is seen. Old pools are left alive — psycopg2's
# ThreadedConnectionPool is safe to share across threads.
_pools: dict = {}
_pools_lock = threading.Lock()

MAX_POOLS = 50   # safety cap; old entries evicted on overflow


def get_db_type():
    """Returns the current active database type."""
    return active_connection.get("db_type", "postgres")


def _get_pool_key() -> tuple:
    """Returns a hashable key from the current per-request connection params."""
    return (
        active_connection.get("db_type", "postgres"),
        active_connection["host"],
        active_connection["port"],
        active_connection["database"],
        active_connection["username"],
        active_connection["password"],
    )


class PooledConnection:
    """Wraps a pooled connection so .close() returns it to the pool
    instead of actually closing it. Lets all existing code continue
    calling conn.close() without changes."""

    def __init__(self, conn, connection_pool):
        self._conn = conn
        self._pool = connection_pool

    def close(self):
        try:
            self._conn.rollback()
        except Exception:
            pass
        self._pool.putconn(self._conn)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def get_connection():
    """Returns a database connection for the active db_type.
    PostgreSQL uses per-key connection pooling; MySQL and Oracle use
    direct connections (pooling for those is a future enhancement)."""

    if not active_connection["host"]:
        raise Exception("No active database connection selected.")

    db_type = get_db_type()

    if db_type == "postgres":
        return _get_postgres_connection()
    elif db_type == "mysql":
        return _get_mysql_connection()
    elif db_type == "oracle":
        return _get_oracle_connection()
    elif db_type == "sqlite":
        return _get_sqlite_connection()
    else:
        raise Exception(f"Unsupported database type: {db_type}")


def _get_postgres_connection():
    """Returns a connection from a per-key ThreadedConnectionPool.

    Each unique (host, port, database, user, password) combination gets its
    own pool, so concurrent users with different credentials never share
    connections and pool churn is eliminated for users with stable settings.
    A threading.Lock prevents two threads from creating the same pool at once.
    """
    key = _get_pool_key()

    with _pools_lock:
        if key not in _pools:
            # Evict the oldest entry if we're at the cap
            if len(_pools) >= MAX_POOLS:
                oldest_key = next(iter(_pools))
                try:
                    _pools[oldest_key].closeall()
                except Exception:
                    pass
                del _pools[oldest_key]

            _pools[key] = pg_pool.ThreadedConnectionPool(
                minconn=1,
                maxconn=10,
                dbname=active_connection["database"],
                user=active_connection["username"],
                host=active_connection["host"],
                port=active_connection["port"],
                password=active_connection["password"],
            )

    conn = _pools[key].getconn()
    return PooledConnection(conn, _pools[key])


def _get_mysql_connection():
    import pymysql

    conn = pymysql.connect(
        host=active_connection["host"],
        port=int(active_connection["port"]),
        database=active_connection["database"],
        user=active_connection["username"],
        password=active_connection["password"],
    )
    return conn


def _get_oracle_connection():
    import oracledb

    dsn = (
        f'{active_connection["host"]}:'
        f'{active_connection["port"]}/'
        f'{active_connection["database"]}'
    )

    conn = oracledb.connect(
        user=active_connection["username"],
        password=active_connection["password"],
        dsn=dsn,
    )
    return conn


def _get_sqlite_connection():
    import sqlite3

    db_path = active_connection["database"]
    conn = sqlite3.connect(db_path)
    return conn