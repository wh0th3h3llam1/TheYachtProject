"""The AI loop with a fake Claude client: checks tool calls hit the database and the loop ends."""
from types import SimpleNamespace as NS

import pytest

from eris.ai.assistant import Assistant
from eris.sources.simulator import Simulator


class FakeMessages:
    def __init__(self):
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            assert kw["fallbacks"] == "default" and kw["thinking"] == {"type": "adaptive"}
            return NS(stop_reason="tool_use", model="m", content=[
                NS(type="tool_use", id="t1", name="get_latest", input={"prefix": "propulsion.port"}),
                NS(type="tool_use", id="t2", name="list_events", input={"hours": 1, "open_only": True})])
        results = kw["messages"][-1]["content"]
        assert [r["tool_use_id"] for r in results] == ["t1", "t2"]      # all results in one message
        assert "propulsion.port.rpm" in results[0]["content"]
        return NS(stop_reason="end_turn", model="m", content=[NS(type="text", text="Port main at 1,650 rpm.")])


@pytest.mark.asyncio
async def test_ask_runs_tools_against_db(pipeline, store):
    sim = Simulator(emit=None, scenario="cruise")
    for _ in range(5):
        await pipeline.ingest_delta(sim.step())
    ai = Assistant(store, "claude-opus-5-5", enabled=False)
    ai.client = NS(beta=NS(messages=FakeMessages()))
    res = await ai.ask("How is the port main?")
    assert res["answer"] == "Port main at 1,650 rpm."
    assert [t["tool"] for t in res["trace"]] == ["get_latest", "list_events"]


@pytest.mark.asyncio
async def test_ai_off_without_credentials(store, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("eris.ai.assistant.Path.home", lambda: __import__("pathlib").Path("/nonexistent"))
    ai = Assistant(store, "claude-opus-5-5")
    assert not ai.enabled
    assert "ANTHROPIC_API_KEY" in (await ai.ask("hi"))["answer"]
    report = await ai.watch_report(1)
    assert report["kind"] == "report"
