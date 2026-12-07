"""The ingest pipeline: validate -> store -> derive -> rules -> anomalies -> publish.

One `Pipeline` instance owns the in-memory live state. Every source (HTTP
batch, WebSocket, Signal K subscription, CSV backfill, simulator) calls
`ingest_delta`, so the path from wire to dashboard is the same for all.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Awaitable, Callable

from . import registry
from .anomaly import Detector
from .live import Hub
from .rules import RuleEngine
from .signalk import Reading, parse_delta
from .store import Store
from .transform import derive

log = logging.getLogger("eris.pipeline")

OnAlarm = Callable[[dict], Awaitable[None]]


class Pipeline:
    def __init__(self, store: Store, hub: Hub, on_alarm: OnAlarm | None = None):
        self.store = store
        self.hub = hub
        self.on_alarm = on_alarm
        self.registry = registry.load()
        self.state: dict[str, float] = {}
        self.state_time: dict[str, datetime] = {}
        self.rules = RuleEngine()
        self.detector = Detector()
        self.lock = asyncio.Lock()
        self.stats = {"deltas": 0, "readings": 0, "rejected": 0, "derived": 0, "events": 0}

    async def warm_start(self) -> None:
        """Reload last values and learned baselines so a restart does not forget."""
        for row in await self.store.latest():
            self.state[row["path"]] = row["value"]
            self.state_time[row["path"]] = row["time"]
        self.detector.load(await self.store.baselines())
        for ev in await self.store.events(open_only=True, limit=1000):
            key = (ev["code"], ev["subject"])
            self.rules.open.add(key)
            self.rules.last_seen[key] = datetime.now(timezone.utc)

    async def ingest_delta(self, delta: dict) -> dict:
        readings, rejected = parse_delta(delta, self.registry)
        return await self.ingest(readings, rejected_count=len(rejected), rejected=rejected)

    async def ingest(self, readings: list[Reading], rejected_count: int = 0, rejected=None) -> dict:
        async with self.lock:
            self.stats["deltas"] += 1
            if rejected:
                await self.store.quarantine(rejected)
                self.stats["rejected"] += rejected_count
            if not readings:
                return {"accepted": 0, "rejected": rejected_count, "derived": 0, "events": 0}
            readings.sort(key=lambda r: r.time)
            t = readings[-1].time
            changed: set[str] = set()
            for r in readings:
                self.state[r.path] = r.value
                self.state_time[r.path] = r.time
                changed.add(r.path)

            derived = derive(self.state, t)
            for d in derived:
                self.state_time[d.path] = t
            soc = [Reading(t, f"electrical.dc.startBanks.{bank}.soc", v, "twin")
                   for bank, v in self.rules.bank_soc().items()]
            await self.store.write_readings(readings + derived + soc)

            new_events = []
            for f in self.rules.evaluate(self.state, t, changed):
                ev = await self._open(t, f.code, f.severity, f.subject, f.message, f.data)
                if ev:
                    new_events.append(ev)
            for a in self.detector.observe(self.state, changed):
                key = ("ANOMALY", a.path)
                self.rules.last_seen[key] = t
                ev = await self._open(t, "ANOMALY", "advisory", a.path,
                                      f"{a.path} = {a.value:.1f} is {a.z:+.1f} sd from its learned normal "
                                      f"{a.mean:.1f} ± {a.std:.1f} at {a.regime} rpm",
                                      {"value": a.value, "mean": a.mean, "std": a.std, "z": a.z, "regime": a.regime})
                if ev:
                    new_events.append(ev)
            for code, subject in self.rules.to_clear(t):
                if await self.store.clear_events(code, subject, t):
                    await self.hub.publish({"type": "event.cleared", "code": code, "subject": subject, "time": t})

            self.stats["readings"] += len(readings)
            self.stats["derived"] += len(derived)
            self.stats["events"] += len(new_events)
            for ev in new_events:
                await self.hub.publish({"type": "event", "event": ev})
                if self.on_alarm and ev["severity"] in ("warn", "alarm"):
                    asyncio.create_task(self._safe_on_alarm(ev))
            return {"accepted": len(readings), "rejected": rejected_count,
                    "derived": len(derived), "events": len(new_events)}

    async def _open(self, t, code, severity, subject, message, data):
        key = (code, subject)
        self.rules.last_seen[key] = t
        ev = await self.store.open_event(time=t, code=code, severity=severity, subject=subject,
                                         message=message, data=data)
        self.rules.open.add(key)
        return ev

    async def _safe_on_alarm(self, ev: dict) -> None:
        try:
            await self.on_alarm(ev)
        except Exception:  # an AI failure must never stop ingest
            log.exception("alarm hook failed for event %s", ev.get("id"))

    async def flush_baselines(self) -> None:
        await self.store.save_baselines(self.detector.dump_dirty())

    def snapshot(self) -> dict:
        return {"time": datetime.now(timezone.utc),
                "values": dict(self.state),
                "times": {k: v for k, v in self.state_time.items()}}
