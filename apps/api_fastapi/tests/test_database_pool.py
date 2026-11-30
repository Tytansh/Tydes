import sys
from types import SimpleNamespace

import pytest

from app.core import database


@pytest.fixture
def pools(monkeypatch):
    created = []
    class FakePool:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.opened = 0
            self.closed = False
            created.append(self)
        def open(self):
            self.opened += 1
        def connection(self):
            return self
        def close(self, *, timeout):
            assert timeout == 5
            self.closed = True
    monkeypatch.setattr(database, "_pools", {})
    monkeypatch.setitem(sys.modules, "psycopg_pool", SimpleNamespace(ConnectionPool=FakePool))
    return created


def test_repositories_share_a_bounded_pool_per_transaction_mode(pools):
    url = "postgresql://synthetic.invalid/tydes"
    first = database.database_connection(url, autocommit=True)
    second = database.database_connection(url, autocommit=True)
    transaction = database.database_connection(url, autocommit=False)
    assert first is second
    assert transaction is not first
    assert len(pools) == 2
    for pool in pools:
        assert pool.opened == 1
        assert pool.options["max_size"] == 3
        assert pool.options["min_size"] == 0
        assert pool.options["max_waiting"] == 32
        assert pool.options["timeout"] == 5
        options = pool.options["kwargs"]
        assert options["connect_timeout"] == 5
        assert "statement_timeout=15000" in options["options"]
        assert "lock_timeout=5000" in options["options"]


def test_shutdown_closes_and_resets_pool_registry(pools):
    first = database.database_connection("postgresql://synthetic.invalid/tydes", autocommit=True)
    database.close_database_pools()
    assert first.closed
    assert not database._pools
    second = database.database_connection("postgresql://synthetic.invalid/tydes", autocommit=True)
    assert second is not first


def test_configured_search_path_is_preserved_alongside_timeouts(pools):
    pool = database.database_connection(
        "postgresql://synthetic.invalid/tydes?options=-c%20search_path%3Disolated_test_schema",
        autocommit=True,
    )
    options = pool.options["kwargs"]["options"]
    assert options.startswith("-c search_path=isolated_test_schema ")
    assert "statement_timeout=15000" in options
