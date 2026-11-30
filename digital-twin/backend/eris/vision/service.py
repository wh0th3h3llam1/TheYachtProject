"""Store confirmed detections, open alarms for them and push both to every dashboard."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from psycopg.rows import dict_row

from . import LABELS, cameras

SEVERITY = {"fire": "alarm", "smoke": "alarm", "water": "alarm", "sparks": "warn", "alarm_beacon": "warn"}


class VisionService:
    def __init__(self, store, hub, on_alarm=None) -> None:
        self.store, self.hub, self.on_alarm = store, hub, on_alarm

    async def record(self, *, camera: str, cls: str, conf: float, box: list[float], source: str,
                     video_t: float | None = None, model: str | None = None) -> dict:
        cam = cameras.by_id(camera)
        space = cam.space if cam else camera
        now = datetime.now(timezone.utc)
        ev = await self.store.open_event(
            time=now, code=f"vision.{cls}", severity=SEVERITY[cls], subject=camera,
            message=f"{LABELS[cls]} in the {space.lower()} ({camera}{', simulated' if source == 'simulated' else ''}).",
            data={"camera": camera, "space": space, "cls": cls, "conf": conf, "box": box, "source": source,
                  "video_t": video_t, "model": model})
        async with self.store.pool.connection() as conn:
            conn.row_factory = dict_row
            row = await (await conn.execute(
                """insert into vision_event(time, camera, cls, conf, box, video_t, source, model, event_id)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning *""",
                (now, camera, cls, conf, json.dumps(box), video_t, source, model, ev["id"] if ev else None))).fetchone()
        await self.hub.publish({"type": "vision", "detection": row})
        if ev:  # a new alarm (not a repeat of one already open on this camera)
            await self.hub.publish({"type": "event", "event": ev})
            if self.on_alarm:
                await self.on_alarm(ev)
        return {"detection": row, "event": ev}

    async def resolve(self, camera: str | None = None) -> int:
        """Clear open camera alarms (all cameras, or one). Returns how many were cleared."""
        now = datetime.now(timezone.utc)
        async with self.store.pool.connection() as conn:
            conn.row_factory = dict_row
            where = "code like 'vision.%%' and cleared_at is null" + (" and subject = %s" if camera else "")
            rows = await (await conn.execute(f"update event set cleared_at = %s where {where} returning code, subject",
                                             (now, camera) if camera else (now,))).fetchall()
            await conn.execute("update vision_event set resolved_at = %s where resolved_at is null"
                               + (" and camera = %s" if camera else ""), (now, camera) if camera else (now,))
        for r in rows:
            await self.hub.publish({"type": "event.cleared", "code": r["code"], "subject": r["subject"], "time": now})
        return len(rows)

    async def recent(self, limit: int = 50) -> list[dict]:
        async with self.store.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(
                "select * from vision_event order by time desc limit %s", (min(limit, 500),))).fetchall()
