"""All SQL lives here. The rest of the code talks to `Store`."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .signalk import Reading, Rejected

MAX_POINTS = 2000          # cap rows per history series returned to clients


class Store:
    def __init__(self, pool: AsyncConnectionPool, has_rollup: bool = False):
        self.pool = pool
        self.has_rollup = has_rollup

    # ---------------- writes ----------------
    async def write_readings(self, readings: list[Reading]) -> int:
        if not readings:
            return 0
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                async with cur.copy("copy reading (time, path, value, source) from stdin") as cp:
                    for r in readings:
                        await cp.write_row((r.time, r.path, r.value, r.source))
                # newest value per path wins
                newest: dict[str, Reading] = {}
                for r in readings:
                    if r.path not in newest or r.time >= newest[r.path].time:
                        newest[r.path] = r
                await cur.executemany(
                    """insert into latest(path, time, value, source) values (%s, %s, %s, %s)
                       on conflict (path) do update set time = excluded.time, value = excluded.value,
                         source = excluded.source where latest.time <= excluded.time""",
                    [(r.path, r.time, r.value, r.source) for r in newest.values()])
        return len(readings)

    async def quarantine(self, rejected: list[Rejected]) -> None:
        if not rejected:
            return
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                "insert into quarantine(path, value, source, reason) values (%s, %s, %s, %s)",
                [(r.path, json.dumps(r.value, default=str), r.source, r.reason) for r in rejected])

    async def open_event(self, *, time: datetime, code: str, severity: str, subject: str,
                         message: str, data: dict) -> dict | None:
        """Insert an alarm unless the same code+subject is already open. Returns the new row."""
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            cur = await conn.execute(
                """insert into event(time, code, severity, subject, message, data)
                   select %s, %s, %s, %s, %s, %s
                   where not exists (select 1 from event where code = %s and subject = %s and cleared_at is null)
                   returning *""",
                (time, code, severity, subject, message, json.dumps(data, default=str), code, subject))
            return await cur.fetchone()

    async def clear_events(self, code: str, subject: str, time: datetime) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "update event set cleared_at = %s where code = %s and subject = %s and cleared_at is null",
                (time, code, subject))
            return cur.rowcount

    async def set_explanation(self, event_id: int, text: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("update event set explanation = %s where id = %s", (text, event_id))

    async def ack_event(self, event_id: int) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute("update event set acked_at = now() where id = %s and acked_at is null", (event_id,))
            return cur.rowcount == 1

    async def add_insight(self, kind: str, title: str, body: str, data: dict | None = None) -> dict:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            cur = await conn.execute(
                "insert into insight(kind, title, body, data) values (%s, %s, %s, %s) returning *",
                (kind, title, body, json.dumps(data or {}, default=str)))
            return await cur.fetchone()

    async def save_baselines(self, rows: list[tuple]) -> None:
        if not rows:
            return
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                """insert into baseline(path, regime, n, mean, m2, updated) values (%s, %s, %s, %s, %s, now())
                   on conflict (path, regime) do update set n = excluded.n, mean = excluded.mean,
                     m2 = excluded.m2, updated = now()""", rows)

    # ---------------- reads ----------------
    async def latest(self, prefix: str | None = None) -> list[dict]:
        sql = """select l.path, l.time, l.value, l.source, p.unit, p.kind, p.sensed, p.derived
                 from latest l join point p using (path)"""
        args: tuple = ()
        if prefix:
            sql += " where l.path like %s"
            args = (prefix.rstrip(".") + "%",)
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(sql + " order by l.path", args)).fetchall()

    async def points(self, prefix: str | None = None) -> list[dict]:
        sql = "select * from point"
        args: tuple = ()
        if prefix:
            sql += " where path like %s"
            args = (prefix.rstrip(".") + "%",)
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(sql + " order by path", args)).fetchall()

    async def history(self, paths: list[str], start: datetime, end: datetime,
                      bucket_s: int | None = None) -> dict[str, list[dict]]:
        """Bucketed avg/min/max per path. Bucket defaults to keep ≤ MAX_POINTS rows per series."""
        span = max((end - start).total_seconds(), 1)
        bucket_s = max(int(bucket_s or 0), int(span // MAX_POINTS) + 1, 1)
        use_rollup = self.has_rollup and bucket_s >= 60
        if use_rollup:
            sql = """select time_bucket(make_interval(secs => %s), bucket) as t, path,
                            avg(avg) as avg, min(min) as min, max(max) as max, sum(n) as n
                     from reading_1m where path = any(%s) and bucket >= %s and bucket < %s
                     group by t, path order by path, t"""
        else:
            sql = """select date_bin(make_interval(secs => %s), time, timestamptz '2000-01-01') as t, path,
                            avg(value) as avg, min(value) as min, max(value) as max, count(*) as n
                     from reading where path = any(%s) and time >= %s and time < %s
                     group by t, path order by path, t"""
        out: dict[str, list[dict]] = {p: [] for p in paths}
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            for r in await (await conn.execute(sql, (bucket_s, paths, start, end))).fetchall():
                out[r["path"]].append({"t": r["t"], "avg": r["avg"], "min": r["min"], "max": r["max"], "n": r["n"]})
        return out

    async def stats(self, path: str, start: datetime, end: datetime) -> dict:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(
                """select count(*) as n, avg(value) as mean, min(value) as min, max(value) as max,
                          stddev_samp(value) as stddev,
                          percentile_cont(0.5) within group (order by value) as median,
                          min(time) as first, max(time) as last
                   from reading where path = %s and time >= %s and time < %s""",
                (path, start, end))).fetchone()

    async def events(self, *, open_only: bool = False, since: datetime | None = None,
                     limit: int = 100, severity: str | None = None) -> list[dict]:
        where, args = [], []
        if open_only:
            where.append("cleared_at is null")
        if since:
            where.append("time >= %s"); args.append(since)
        if severity:
            where.append("severity = %s"); args.append(severity)
        sql = "select * from event" + (" where " + " and ".join(where) if where else "")
        sql += " order by time desc limit %s"
        args.append(min(limit, 1000))
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(sql, args)).fetchall()

    async def event(self, event_id: int) -> dict | None:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute("select * from event where id = %s", (event_id,))).fetchone()

    async def insights(self, kind: str | None = None, limit: int = 20) -> list[dict]:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            if kind:
                cur = await conn.execute("select * from insight where kind = %s order by time desc limit %s", (kind, limit))
            else:
                cur = await conn.execute("select * from insight order by time desc limit %s", (limit,))
            return await cur.fetchall()

    async def baselines(self) -> list[dict]:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute("select * from baseline")).fetchall()

    async def quarantined(self, limit: int = 50) -> list[dict]:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(
                """select path, reason, count(*) as n, max(received_at) as last_seen
                   from quarantine group by path, reason order by last_seen desc limit %s""", (limit,))).fetchall()

    async def counts(self) -> dict:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            since = datetime.now(timezone.utc) - timedelta(hours=1)
            return await (await conn.execute(
                """select (select count(*) from reading where time >= %s) as readings_last_hour,
                          (select count(*) from latest) as live_paths,
                          (select count(*) from point) as registry_paths,
                          (select count(*) from event where cleared_at is null) as open_alarms,
                          (select count(*) from quarantine) as quarantined""", (since,))).fetchone()
