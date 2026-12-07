"""Alembic migrations: they build exactly the schema of the SQLAlchemy models, and older databases are migrated
in place rather than recreated."""
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from eris_monitor.db import Database
from eris_monitor.db.models import Base

BACKEND = Path(__file__).resolve().parents[1]


def _url(tmp_path: Path, name: str = "m.db") -> str:
    return f"sqlite:///{(tmp_path / name).as_posix()}"


def _schema(engine) -> dict[str, set[str]]:
    insp = inspect(engine)
    return {t: {c["name"] for c in insp.get_columns(t)} for t in insp.get_table_names() if t != "alembic_version"}


def _metadata_schema() -> dict[str, set[str]]:
    return {name: {c.name for c in table.columns} for name, table in Base.metadata.tables.items()}


def _revision(engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def test_upgrade_head_on_empty_sqlite_matches_the_models(tmp_path):
    # Through alembic.ini, the way a person would run it.
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", _url(tmp_path))
    command.upgrade(cfg, "head")

    db = Database(_url(tmp_path))
    try:
        assert _schema(db.engine) == _metadata_schema()
        with db.engine.connect() as conn:   # nothing left for autogenerate to add: types, indexes, nullability agree
            diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
        assert diff == []
        with db.engine.connect() as conn:
            triggers = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'"))}
        assert {f"{t}_no_{v}" for t in ("graph_node", "graph_edge") for v in ("update", "delete")} <= triggers
        assert _revision(db.engine) == "0002"
    finally:
        db.dispose()


def test_a_fresh_database_is_created_and_stamped(tmp_path):
    db = Database(_url(tmp_path))
    try:
        assert db.ensure_schema() == "created"
        assert _revision(db.engine) == "0002"
        assert _schema(db.engine) == _metadata_schema()
        assert db.ensure_schema() == "upgraded"     # second start: nothing to do
    finally:
        db.dispose()


def test_a_database_from_before_migrations_is_migrated_not_recreated(tmp_path):
    db = Database(_url(tmp_path))
    try:
        db._alembic("upgrade", "0001")              # the schema create_all built before this change
        with db.engine.begin() as conn:
            conn.execute(text("DROP TABLE alembic_version"))
            conn.execute(text("INSERT INTO kv (key, value, updated_ts) VALUES ('keep-me', '{\"a\": 1}', 1.0)"))
        assert "state" in {c["name"] for c in inspect(db.engine).get_columns("outbox")}   # old outbox shape

        assert db.ensure_schema() == "baselined"
        assert _revision(db.engine) == "0002"
        assert _schema(db.engine) == _metadata_schema()
        with db.engine.connect() as conn:
            assert conn.execute(text("SELECT key FROM kv")).scalar() == "keep-me"
    finally:
        db.dispose()


def test_rows_in_the_old_outbox_are_kept_aside(tmp_path):
    db = Database(_url(tmp_path))
    try:
        db._alembic("upgrade", "0001")
        with db.engine.begin() as conn:
            conn.execute(text("INSERT INTO outbox (id, state, sha256, size, path, attempts, created_ts) "
                              "VALUES ('alt-1', 'pending', 'x', 1, 'p', 0, 1.0)"))
        db.migrate()
        tables = set(inspect(db.engine).get_table_names())
        assert {"outbox", "outbox_legacy"} <= tables
        with db.engine.connect() as conn:
            assert conn.execute(text("SELECT id FROM outbox_legacy")).scalar() == "alt-1"
    finally:
        db.dispose()


def test_downgrade_to_base_and_back(tmp_path):
    db = Database(_url(tmp_path))
    try:
        db.migrate()
        db._alembic("downgrade", "base")
        assert _schema(db.engine) == {}
        db.migrate()
        assert _schema(db.engine) == _metadata_schema()
    finally:
        db.dispose()
