"""Engine, sessions and schema creation.

``Database.write()`` is the only way services change data. It is also where the
failure-injection tests break the disk: while ``fail_writes`` is set every write raises
:class:`StorageError`, and callers are expected to keep working (queue and retry).
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import APPEND_ONLY_TABLES, Base

log = logging.getLogger("eris_monitor.db")
MIGRATIONS = Path(__file__).resolve().parent / "migrations"
BASELINE_REVISION = "0001"  # the schema create_all produced before migrations were added


class StorageError(RuntimeError):
    """A write could not be stored (real or injected)."""


def append_only_ddl(dialect: str) -> list[str]:
    stmts: list[str] = []
    if dialect == "sqlite":
        for t in APPEND_ONLY_TABLES:
            for verb in ("UPDATE", "DELETE"):
                stmts.append(
                    f"CREATE TRIGGER IF NOT EXISTS {t}_no_{verb.lower()} BEFORE {verb} ON {t} "
                    f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
    elif dialect == "postgresql":
        stmts.append(
            "CREATE OR REPLACE FUNCTION yw_append_only() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END; $$ LANGUAGE plpgsql")
        for t in APPEND_ONLY_TABLES:
            stmts.append(f"DROP TRIGGER IF EXISTS {t}_append_only ON {t}")
            stmts.append(f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
                         f"FOR EACH ROW EXECUTE FUNCTION yw_append_only()")
    return stmts


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        kwargs: dict = {"future": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
            if ":memory:" in url or url in ("sqlite://", "sqlite:///"):
                kwargs["poolclass"] = StaticPool
        else:
            kwargs["pool_pre_ping"] = True
        self.engine: Engine = create_engine(url, **kwargs)
        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_conn, _):  # noqa: ANN001
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA busy_timeout=15000")
                cur.close()
        self._Session = sessionmaker(self.engine, expire_on_commit=False, future=True)
        self.fail_writes = False  # failure injection: simulate a full or failing disk
        self.write_failures = 0
        self._wlock = threading.RLock() if self.engine.dialect.name == "sqlite" else None

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    def create_all(self) -> None:
        """Create the schema directly (tests, replay harness). Production uses migrate()."""
        Base.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            for stmt in append_only_ddl(self.dialect):
                conn.execute(text(stmt))

    def _alembic(self, fn: str, revision: str) -> None:
        from alembic import command
        from alembic.config import Config

        cfg = Config()
        cfg.set_main_option("script_location", str(MIGRATIONS))
        cfg.set_main_option("sqlalchemy.url", self.url.replace("%", "%%"))
        with self.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            getattr(command, fn)(cfg, revision)

    def migrate(self) -> None:
        """Bring the schema to the latest Alembic revision."""
        self._alembic("upgrade", "head")

    def stamp(self, revision: str) -> None:
        """Record ``revision`` as applied without running it."""
        self._alembic("stamp", revision)

    def ensure_schema(self) -> str:
        """Create or migrate the schema at start-up. Returns what was done.

        * empty database: ``create_all`` (fast, and identical to the migrations; a test checks that), then
          stamp it at head -> ``"created"``
        * database already under Alembic: upgrade to head -> ``"upgraded"``
        * database made by ``create_all`` before migrations existed: it matches revision 0001, so stamp 0001 and
          upgrade from there -> ``"baselined"``. Nothing is recreated and no rows are lost.
        """
        from sqlalchemy import inspect

        tables = set(inspect(self.engine).get_table_names())
        if "alembic_version" in tables:
            self.migrate()
            return "upgraded"
        if not tables & set(Base.metadata.tables):
            self.create_all()
            self.stamp("head")
            return "created"
        self.stamp(BASELINE_REVISION)
        self.migrate()
        log.info("database had no migration history; stamped %s and upgraded to head", BASELINE_REVISION)
        return "baselined"

    @contextmanager
    def read(self) -> Iterator[Session]:
        s = self._Session()
        try:
            yield s
        finally:
            s.close()

    @contextmanager
    def write(self) -> Iterator[Session]:
        if self.fail_writes:
            self.write_failures += 1
            raise StorageError("write failed: disk I/O error (injected)")
        s = self._Session()
        lock = self._wlock
        if lock:
            lock.acquire()
        try:
            yield s
            s.commit()
        except SQLAlchemyError as exc:
            s.rollback()
            self.write_failures += 1
            raise StorageError(str(exc).splitlines()[0]) from exc
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()
            if lock:
                lock.release()

    def ping(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except SQLAlchemyError:
            return False

    def dispose(self) -> None:
        self.engine.dispose()
