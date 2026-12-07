"""Claude on top of the twin: answers, alarm explanations, watch reports.

Uses the Messages API with a small tool loop (tools in tools.py are read-only
queries on the twin's database). The database lives on the boat's own server,
so the loop runs there too and only questions and query results go to the API.

Everything degrades gracefully: with no API key (or ERIS_AI=off) the rules,
anomalies and dashboard keep working and AI endpoints say AI is off.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone

import anthropic

from .. import registry
from ..store import Store
from ..units import to_display
from .tools import TOOLS, ToolRunner

log = logging.getLogger("eris.ai")

MAX_TOOL_ROUNDS = 8
FALLBACK_BETA = "server-side-fallback-2026-07-01"

VESSEL = """\
Vessel: M/Y Eris, ex-USCG Point-class cutter, 82 ft, hull C-1907. Source of truth: github.com/ahb-sjsu/eris.
Plant (owner-confirmed): 2x Cummins VT900M mains (milspec VT1710) through Twin Disc gears; 2x Detroit Diesel 2-71
gensets, 20 kW each, 440 V three-phase DELTA with floating neutral, so AC volts are line-to-line only.
Start banks: three 24 V banks, each two 12 V truck batteries in series (mainPort, mainStarboard, generators shared
by both gensets, so a fault there threatens both gensets). BMS rules from software/bms: LOW_VOLTS rested <24.4 V warn,
<23.8 V alarm; IMBALANCE |midpoint - V/2| > 0.35 V means one battery of the pair is failing; CHARGE_FAIL running >5 min
and <26 V; SAG_TREND cranking minimum 0.8 V below baseline.
Tanks (gal): fuel wing port 920, wing starboard 920, day 186 (2,026 total); fresh water 1,500.
Hull: LWL about 78 ft, beam 17.5 ft, draft about 6 ft. Hull speed about 11.8 kn; Fn 0.30-0.40 is upper displacement.
Owner-reported cruise: 9.6 kn at 14 gph combined (about 4 gph of that is house load); range about 1,500 nm no reserve.
Raw water: each main has its own sea chest; the gensets and the fire pump share one auxiliary sea chest.
Known gaps (not sensed yet): fuel flow meters, battery midpoint taps and current shunts, hydraulic pressure,
fresh-water pressure, bilge, house DC bank. Fuel burn is an estimate from speed until flow meters are fitted.
"""

SYSTEM = f"""You are the watch officer's assistant for the digital twin of a motor yacht. You answer questions \
about the vessel's systems using the twin's telemetry database, which you can query with tools.

{VESSEL}
How to work:
- Base every number on a tool result from this conversation. If the data is missing, say which path is missing.
- Use list_points when unsure of a path. Paths follow schema/points.yaml (e.g. propulsion.port.egt.left).
- Values come back in display units (°F, psi, %, kn). Give units with every number and the time window used.
- Say when a value comes from a candidate sensor that is not fitted, or from a twin estimate.
- Keep answers short: the answer first, then up to five bullets of supporting numbers, then one line on what to \
check next if something looks wrong. Plain words a skipper understands. No headings.
- You cannot change anything aboard; never claim you did."""


def has_credentials() -> bool:
    """The SDK also reads `ant auth login` profiles from ~/.config/anthropic."""
    if any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
                                         "ANTHROPIC_FEDERATION_RULE_ID")):
        return True
    return (Path.home() / ".config" / "anthropic").exists()


def _text(resp) -> str:
    return "".join(b.text for b in resp.content if b.type == "text").strip()


class Assistant:
    def __init__(self, store: Store, model: str, enabled: bool = True):
        self.store = store
        self.model = model
        self.tools = ToolRunner(store)
        self.client: anthropic.AsyncAnthropic | None = None
        self.reason_off = None
        self._explain_lock = asyncio.Semaphore(1)
        if not enabled:
            self.reason_off = "AI is turned off (ERIS_AI=off)."
            return
        if not has_credentials():
            self.reason_off = "AI is off: no Anthropic credentials. Set ANTHROPIC_API_KEY to turn it on."
            return
        self.client = anthropic.AsyncAnthropic()

    @property
    def enabled(self) -> bool:
        return self.client is not None

    async def _create(self, **kw):
        return await self.client.beta.messages.create(
            model=self.model,
            betas=[FALLBACK_BETA],
            fallbacks="default",                 # retry on a fallback model if a request is declined
            thinking={"type": "adaptive"},
            **kw,
        )

    # ------------------------------------------------------------------ ask
    async def ask(self, question: str, history: list[dict] | None = None) -> dict:
        """Answer a question with tool calls against the database. Returns answer + trace."""
        if not self.enabled:
            return {"answer": self.reason_off, "trace": [], "ai": False}
        messages = list(history or []) + [{"role": "user", "content": question}]
        trace = []
        for _ in range(MAX_TOOL_ROUNDS):
            resp = await self._create(
                max_tokens=16000,
                output_config={"effort": "medium"},
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                tools=TOOLS,
                messages=messages,
            )
            if resp.stop_reason == "refusal":
                return {"answer": "The model declined this question.", "trace": trace, "ai": True}
            messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "pause_turn":
                continue
            calls = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not calls:
                return {"answer": _text(resp) or "(no answer)", "trace": trace, "ai": True, "model": resp.model}
            results = []
            for c in calls:
                try:
                    out = await self.tools.run(c.name, dict(c.input))
                    results.append({"type": "tool_result", "tool_use_id": c.id, "content": out[:60000]})
                    trace.append({"tool": c.name, "input": c.input})
                except Exception as e:
                    results.append({"type": "tool_result", "tool_use_id": c.id,
                                    "content": f"Error: {e}", "is_error": True})
                    trace.append({"tool": c.name, "input": c.input, "error": str(e)})
            messages.append({"role": "user", "content": results})
        return {"answer": "Stopped after too many lookups; try a narrower question.", "trace": trace, "ai": True}

    # -------------------------------------------------------- explain alarm
    async def explain_event(self, event: dict) -> str | None:
        """Write likely causes and a check-now list for one alarm, from the data around it."""
        if not self.enabled:
            return None
        async with self._explain_lock:
            subject = event["subject"]
            machine = ".".join(subject.split(".")[:2]) if subject.startswith("propulsion") else \
                ".".join(subject.split(".")[:3]) if subject.startswith("electrical.generators") else subject
            prefix = machine if not machine.startswith("startBank") else \
                "electrical.dc.startBanks." + machine.split(".", 1)[1]
            live = await self.tools.t_get_latest(prefix)
            recent = await self.tools.t_list_events(6, False)
            prompt = (
                f"An alarm just fired on the twin.\n\nEvent: {json.dumps(event, default=str)}\n\n"
                f"Current readings for {prefix}: {json.dumps(live)}\n\nOther events in the last 6 h: "
                f"{json.dumps(recent)}\n\nWrite for the person on watch, in this shape and nothing else:\n"
                "Likely cause: one or two sentences, most likely first, citing the readings.\n"
                "Check now: 3 to 5 short numbered steps, safest first.\n"
                "Watch: one line on which reading confirms or clears it.\n"
                "Under 120 words. If the data cannot tell causes apart, say so.")
            resp = await self._create(
                max_tokens=4000,
                output_config={"effort": "low"},
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": prompt}],
            )
            if resp.stop_reason == "refusal":
                return None
            text = _text(resp)
            if text:
                await self.store.set_explanation(event["id"], text)
            return text

    # --------------------------------------------------------- watch report
    async def watch_report(self, hours: float = 24) -> dict:
        """Numbers computed in code, prose by Claude. Saved as an insight."""
        facts = await self.report_facts(hours)
        if not self.enabled:
            body = "AI is off, so this report is numbers only.\n\n" + json.dumps(facts, indent=2, default=str)
            return await self.store.add_insight("report", f"Watch report, last {hours:g} h", body, facts)
        resp = await self._create(
            max_tokens=8000,
            output_config={"effort": "medium"},
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content":
                       f"Write the watch report for the last {hours:g} hours from these computed facts:\n"
                       f"{json.dumps(facts, default=str)}\n\nShape: one-paragraph summary (distance, fuel, "
                       "anything abnormal), then 'Systems' with one line each for mains, gensets, batteries, "
                       "tanks, then 'Follow up' with numbered actions, or 'None'. Under 220 words. "
                       "Only numbers from the facts."}],
        )
        body = _text(resp) if resp.stop_reason != "refusal" else json.dumps(facts, indent=2, default=str)
        return await self.store.add_insight("report", f"Watch report, last {hours:g} h", body, facts)

    async def report_facts(self, hours: float) -> dict:
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        reg = registry.load()
        facts: dict = {"window": {"start": start, "end": end}}

        async def stat(path):
            st = await self.store.stats(path, start, end)
            if not st or not st["n"]:
                return None
            u = reg[path].unit
            return {k: round(to_display(u, st[k])[1], 2) for k in ("mean", "min", "max") if st[k] is not None} | \
                   {"unit": to_display(u, 0)[0], "first": st["first"], "last": st["last"]}

        for side in ("port", "starboard"):
            p = f"propulsion.{side}"
            facts[p] = {k: await stat(f"{p}.{k}") for k in
                        ("rpm", "lubeOilPressure", "freshWaterTemp", "egt.left", "egt.right")}
            hrs = await self.store.stats(f"{p}.hours", start, end)
            if hrs and hrs["n"]:
                facts[p]["run_hours_in_window"] = round((hrs["max"] or 0) - (hrs["min"] or 0), 2)
        for g in ("1", "2"):
            facts[f"genset{g}"] = {"kVA": await stat(f"electrical.generators.{g}.apparentPower"),
                                    "hz": await stat(f"electrical.generators.{g}.frequency")}
        facts["banks"] = {b: await stat(f"electrical.dc.startBanks.{b}.voltage")
                          for b in ("mainPort", "mainStarboard", "generators")}
        fuel = await self.store.stats("tanks.fuel.totalVolume", start, end)
        if fuel and fuel["n"]:
            first = await self.store.history(["tanks.fuel.totalVolume"], start, end, int(hours * 3600 / 4) or 60)
            rows = first["tanks.fuel.totalVolume"]
            if rows:
                facts["fuel_gal"] = {"start": round(rows[0]["avg"], 1), "end": round(rows[-1]["avg"], 1)}
        sog = await self.store.stats("navigation.speedOverGround", start, end)
        if sog and sog["n"] and sog["mean"] is not None:
            span_h = (sog["last"] - sog["first"]).total_seconds() / 3600
            facts["distance_nm_est"] = round(to_display("m/s", sog["mean"])[1] * span_h, 1)
            facts["mean_speed_kn"] = round(to_display("m/s", sog["mean"])[1], 2)
        facts["events"] = [{"time": e["time"], "code": e["code"], "severity": e["severity"],
                            "message": e["message"], "cleared": e["cleared_at"]}
                           for e in await self.store.events(since=start, limit=40)]
        return facts
