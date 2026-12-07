"""Alembic environment for the eris_monitor schema.

The target metadata is ``eris_monitor.db.models.Base.metadata``. Where the database comes from, in order:
a connection handed over by ``Database.migrate()`` (``config.attributes["connection"]``), then
``sqlalchemy.url`` in the Alembic config, then the application settings (``YW_DATABASE_URL`` or the default
SQLite file under ``var/``).

``render_as_batch`` is on because SQLite cannot ALTER most things in place; Alembic copies the table instead.
"""
from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from eris_monitor.db.models import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url")
    if url:
        return url
    from eris_monitor.config import load_settings
    return load_settings().database_url


def _configure(**kw) -> None:
    context.configure(target_metadata=target_metadata, render_as_batch=True, compare_type=True, **kw)


def run_offline() -> None:
    _configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    conn = config.attributes.get("connection")
    if conn is not None:
        _configure(connection=conn)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(_url(), poolclass=NullPool)
    with engine.begin() as conn:
        _configure(connection=conn)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
