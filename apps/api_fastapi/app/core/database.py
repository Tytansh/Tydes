"""Bounded shared connections; never a connection per repository per request."""
from __future__ import annotations

from threading import Lock

_lock = Lock()
_pools: dict[tuple[str, bool], object] = {}


def database_connection(database_url: str, *, autocommit: bool):
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    key = (database_url, autocommit)
    with _lock:
        pool = _pools.get(key)
        if pool is None:
            # Preserve configured search_path (also used by isolated test
            # schemas); a pool timeout must not silently change the schema.
            existing_options = conninfo_to_dict(database_url).get("options", "")
            # Two transaction modes, at most three connections each per process.
            # Timeouts bound queue growth, slow SQL, deadlocks and lost networks.
            pool = ConnectionPool(
                conninfo=database_url,
                min_size=0,
                max_size=3,
                timeout=5,
                max_waiting=32,
                max_idle=120,
                max_lifetime=900,
                open=False,
                kwargs={
                    "autocommit": autocommit,
                    "row_factory": dict_row,
                    "connect_timeout": 5,
                    "options": (existing_options + " -c statement_timeout=15000 -c lock_timeout=5000 -c idle_in_transaction_session_timeout=30000").strip(),
                },
            )
            pool.open()
            _pools[key] = pool
    # Pool context commits/rolls back and returns (rather than closes) connection.
    return pool.connection()


def close_database_pools() -> None:
    with _lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close(timeout=5)
