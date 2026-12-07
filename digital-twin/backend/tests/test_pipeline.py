from datetime import datetime, timedelta, timezone

import pytest

from eris.sources.simulator import Simulator


async def _run(sim, pipeline, n):
    for _ in range(n):
        await pipeline.ingest_delta(sim.step())


@pytest.mark.asyncio
async def test_simulator_to_database_to_alarms(pipeline, store):
    sim = Simulator(emit=None, scenario="cruise")
    await _run(sim, pipeline, 30)
    latest = {r["path"]: r for r in await store.latest()}
    assert "performance.rangeNm" in latest and "tanks.fuel.wingPort.volume" in latest
    assert not await store.events(open_only=True)

    sim.set_scenario("fault")
    await _run(sim, pipeline, 60)
    codes = {e["code"] for e in await store.events(open_only=True)}
    assert {"IMBALANCE", "EGT_SPLIT"} <= codes

    end = datetime.now(timezone.utc) + timedelta(seconds=5)
    hist = await store.history(["propulsion.port.rpm"], end - timedelta(hours=1), end, 10)
    assert hist["propulsion.port.rpm"] and hist["propulsion.port.rpm"][-1]["avg"] > 1000


@pytest.mark.asyncio
async def test_alarm_opens_once_and_clears(pipeline, store):
    sim = Simulator(emit=None, scenario="fault")
    await _run(sim, pipeline, 20)
    imb = [e for e in await store.events() if e["code"] == "IMBALANCE"]
    assert len(imb) == 1                                 # debounced, not one per sample
    sim.set_scenario("cruise")
    await _run(sim, pipeline, 3)
    # pretend HOLD_S has passed
    for k in list(pipeline.rules.last_seen):
        pipeline.rules.last_seen[k] -= timedelta(minutes=5)
    await _run(sim, pipeline, 2)
    assert not [e for e in await store.events(open_only=True) if e["code"] == "IMBALANCE"]


@pytest.mark.asyncio
async def test_unknown_paths_are_quarantined(pipeline, store):
    r = await pipeline.ingest_delta({"updates": [{"values": [{"path": "foo.bar", "value": 1}]}]})
    assert r["rejected"] == 1
    assert (await store.quarantined())[0]["path"] == "foo.bar"
