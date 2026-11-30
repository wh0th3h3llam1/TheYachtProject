"""Subscribe to a Signal K server aboard and feed every delta into the pipeline.

Set SIGNALK_URL, e.g. ws://boat.local:3000/signalk/v1/stream?subscribe=all
Reconnects with backoff; a dropped LTE link costs data, not the process.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

import websockets

log = logging.getLogger("eris.signalk")


async def follow(url: str, on_delta: Callable[[dict], Awaitable[object]], stop: asyncio.Event) -> None:
    backoff = 1.0
    while not stop.is_set():
        try:
            async with websockets.connect(url, ping_interval=20) as ws:
                log.info("connected to Signal K at %s", url)
                backoff = 1.0
                async for raw in ws:
                    msg = json.loads(raw)
                    if "updates" in msg:          # skip the hello message
                        await on_delta(msg)
                    if stop.is_set():
                        break
        except Exception as e:
            log.warning("Signal K connection lost (%s); retrying in %.0fs", e, backoff)
            try:
                await asyncio.wait_for(stop.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 60)
