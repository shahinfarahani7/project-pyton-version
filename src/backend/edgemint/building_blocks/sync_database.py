"""Blocking PostgreSQL access for code paths that are synchronous by design.

The dev task fixtures settle FIBON from synchronous call sites (task create, cancel and
worker result upload). Those writes must still commit in Postgres, so they use a small
blocking engine on the same psycopg driver instead of the async request engine.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine

from .settings import get_settings

_engine: Engine | None = None


def sync_database_configured() -> bool:
    return bool(get_settings().database_url)


def get_sync_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(
            get_settings().require_database_url(),
            pool_pre_ping=True,
            pool_size=4,
            max_overflow=4,
        )
    return _engine


@contextmanager
def sync_transaction(*, isolation: str = "READ COMMITTED") -> Iterator[Connection]:
    with get_sync_engine().connect() as connection:
        connection = connection.execution_options(isolation_level=isolation)
        with connection.begin():
            yield connection


def dispose_sync_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None
