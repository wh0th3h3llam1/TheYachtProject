"""Connection pool and migrations."""
from __future__ import annotations

import logging
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from . import registry

log = logging.getLogger("eris.db")
MIGRATIONS = Path(__file__).parent / "migrations"


async def open_pool(url: str) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(url, min_size=1, max_size=10, open=False, kwargs={"autocommit": True})
    await pool.open(wait=True, timeout=30)
    return pool


async def migrate(pool: AsyncConnectionPool) -> dict:
    """Apply migrations once each, then sync the point registry into `point`."""
    applied = []
    async with pool.connection() as conn:
        await conn.execute((MIGRATIONS / "001_init.sql").read_text())
        done = {r[0] for r in await (await conn.execute("select name from schema_migration")).fetchall()}
        if "001_init" not in done:
            await conn.execute("insert into schema_migration(name) values ('001_init')")
            applied.append("001_init")
        has_ts = (await (await conn.execute(
            "select 1 from pg_available_extensions where name = 'timescaledb'")).fetchone()) is not None
        if has_ts and "002_timescale" not in done:
            async with conn.transaction():
                await conn.execute((MIGRATIONS / "002_timescale.sql").read_text())
            await conn.execute("insert into schema_migration(name) values ('002_timescale')")
            applied.append("002_timescale")
        if "003_vision" not in done:
            async with conn.transaction():
                await conn.execute((MIGRATIONS / "003_vision.sql").read_text())
            await conn.execute("insert into schema_migration(name) values ('003_vision')")
            applied.append("003_vision")
        if not has_ts:
            log.info("timescaledb not available: running on plain PostgreSQL (no compression or rollups)")
        await sync_points(conn)
    return {"applied": applied, "timescaledb": has_ts}


async def sync_points(conn) -> None:
    rows = [(p.path, p.unit, p.kind, p.description, p.sensed, p.derived, p.origin)
            for p in registry.load().values()]
    async with conn.cursor() as cur:
        await cur.executemany(
            """insert into point(path, unit, kind, description, sensed, derived, origin)
               values (%s, %s, %s, %s, %s, %s, %s)
               on conflict (path) do update set unit = excluded.unit, kind = excluded.kind,
                 description = excluded.description, sensed = excluded.sensed,
                 derived = excluded.derived, origin = excluded.origin""",
            rows)
