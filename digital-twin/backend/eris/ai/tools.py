"""Read-only tools the AI can call. Every tool queries the twin's own database;
none can write, so a wrong answer can mislead but cannot change the boat's data."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from ..store import Store
from ..units import to_display


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOLS = [
    {
        "name": "list_points",
        "description": "List telemetry paths in the twin's schema under a prefix, with wire unit, whether the "
                       "sensor is fitted (sensed) and whether the twin computes it (derived). Use this first "
                       "when unsure which path holds a quantity. Example prefixes: 'propulsion.port', "
                       "'electrical.dc.startBanks', 'tanks.fuel', 'performance'.",
        "input_schema": _obj({"prefix": {"type": "string", "description": "Path prefix; empty string for all."}}, ["prefix"]),
        "strict": True,
    },
    {
        "name": "get_latest",
        "description": "Current value of every path under a prefix, converted to display units "
                       "(°F, psi, %, kn, degrees), with the time each value was last reported.",
        "input_schema": _obj({"prefix": {"type": "string"}}, ["prefix"]),
        "strict": True,
    },
    {
        "name": "query_history",
        "description": "Time series for up to 8 paths over the last N hours, bucketed (avg/min/max per bucket), "
                       "in display units. Choose bucket_minutes so the result has at most ~120 buckets.",
        "input_schema": _obj({
            "paths": {"type": "array", "items": {"type": "string"}, "description": "Exact paths from list_points."},
            "hours": {"type": "number", "description": "How far back, 0.1 to 720."},
            "bucket_minutes": {"type": "number", "description": "Bucket width in minutes, at least 0.1."},
        }, ["paths", "hours", "bucket_minutes"]),
        "strict": True,
    },
    {
        "name": "get_stats",
        "description": "Count, mean, median, min, max and standard deviation of one path over the last N hours, "
                       "in display units.",
        "input_schema": _obj({"path": {"type": "string"}, "hours": {"type": "number"}}, ["path", "hours"]),
        "strict": True,
    },
    {
        "name": "list_events",
        "description": "Alarms and advisories (BMS battery rules, engine/genset/tank rules, learned-baseline "
                       "anomalies) from the last N hours, newest first. open_only=true returns only alarms "
                       "that have not cleared.",
        "input_schema": _obj({"hours": {"type": "number"}, "open_only": {"type": "boolean"}}, ["hours", "open_only"]),
        "strict": True,
    },
]


def _round(v):
    return None if v is None else round(float(v), 3)


def _iso(t):
    return t.isoformat(timespec="seconds") if isinstance(t, datetime) else t


class ToolRunner:
    def __init__(self, store: Store):
        self.store = store

    async def run(self, name: str, args: dict) -> str:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            raise ValueError(f"unknown tool {name}")
        return json.dumps(await fn(**args), default=str)

    async def t_list_points(self, prefix: str) -> list[dict]:
        rows = await self.store.points(prefix or None)
        return [{"path": r["path"], "unit": r["unit"], "sensed": r["sensed"], "derived": r["derived"]} for r in rows][:300]

    async def t_get_latest(self, prefix: str) -> list[dict]:
        out = []
        for r in (await self.store.latest(prefix or None))[:300]:
            unit, val = to_display(r["unit"], r["value"])
            out.append({"path": r["path"], "value": _round(val), "unit": unit, "time": _iso(r["time"]),
                        "source": r["source"], "fitted_sensor": r["sensed"]})
        return out

    async def t_query_history(self, paths: list[str], hours: float, bucket_minutes: float) -> dict:
        hours = min(max(hours, 0.1), 720)
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        units = {r["path"]: r["unit"] for r in await self.store.points()}
        series = await self.store.history(paths[:8], start, end, int(max(bucket_minutes, 0.1) * 60))
        out = {}
        for p, rows in series.items():
            u = units.get(p)
            out[p] = {"unit": to_display(u, 0)[0] if u else None,
                      "buckets": [{"t": _iso(r["t"]), "avg": _round(to_display(u, r["avg"])[1]),
                                   "min": _round(to_display(u, r["min"])[1]), "max": _round(to_display(u, r["max"])[1])}
                                  for r in rows[-150:]]}
        return out

    async def t_get_stats(self, path: str, hours: float) -> dict:
        end = datetime.now(timezone.utc)
        st = await self.store.stats(path, end - timedelta(hours=min(max(hours, 0.1), 720)), end)
        unit = next((r["unit"] for r in await self.store.points(path) if r["path"] == path), None)
        conv = lambda v: _round(to_display(unit, v)[1])
        std = st["stddev"]
        if std is not None and unit == "K":
            std = std * 9 / 5                   # a spread converts by scale only
        elif std is not None:
            std = to_display(unit, std)[1]
        return {"path": path, "unit": to_display(unit, 0)[0], "n": st["n"], "mean": conv(st["mean"]),
                "median": conv(st["median"]), "min": conv(st["min"]), "max": conv(st["max"]),
                "stddev": _round(std), "first": _iso(st["first"]), "last": _iso(st["last"])}

    async def t_list_events(self, hours: float, open_only: bool) -> list[dict]:
        since = datetime.now(timezone.utc) - timedelta(hours=min(max(hours, 0.1), 720))
        rows = await self.store.events(open_only=open_only, since=since, limit=50)
        return [{"id": r["id"], "time": _iso(r["time"]), "code": r["code"], "severity": r["severity"],
                 "subject": r["subject"], "message": r["message"], "cleared": _iso(r["cleared_at"])} for r in rows]
