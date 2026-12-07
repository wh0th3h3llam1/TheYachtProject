"""Analyst: a plain-language explanation of an alert, from the best model that answers.

Order: the cloud model (OpenAI-compatible endpoint, key from the environment), then a local
OpenAI-compatible server, then nothing (the template text written by the alert service
stays). The explanation arrives as an update to an alert that already exists, so the alarm
never waits for a model. The model sees the alert, the readings and the vessel's procedure
passages; it is told to cite passages by id, and citations to passages that were not given
to it are dropped. Anything it proposes goes to the governor like any other request.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
from pathlib import Path
from typing import Any

import httpx

from ..schemas import T_ALERT_NEW, T_EXPLANATION
from ..util import new_id, r3

log = logging.getLogger("eris_monitor.llm")

SYSTEM = ("You are the engine-room analyst on a yacht. Explain the alert to the crew in at most four short sentences: "
          "what was seen, what it most likely means, and what to check first. Use only the facts given. "
          "When a procedure passage supports a step, cite it as [id]. Never claim an action was taken.")


def load_passages(path: Path) -> list[dict[str, Any]]:
    """The procedure library: one JSON list or {"passages": [...]} file, or a folder of one-passage JSON files
    (data/procedures/passages). If the file is missing, the sibling passages/ folder is used."""
    path = Path(path)
    if not path.exists() and (path.parent / "passages").is_dir():
        path = path.parent / "passages"
    out: list[dict[str, Any]] = []
    try:
        if path.is_dir():
            for f in sorted(path.glob("*.json")):
                try:
                    out.append(json.loads(f.read_text(encoding="utf-8")))
                except Exception:  # noqa: BLE001 - one bad file must not empty the library
                    continue
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            out = data.get("passages", data) if isinstance(data, dict) else data
    except Exception:
        return []
    return [p for p in out if isinstance(p, dict) and p.get("id") and p.get("text")]


# alert hazard -> passage hazard_types to look for, most specific first
HAZARD_TOPICS = {"fire": ["fire", "electrical", "fuel"], "smoke": ["smoke", "fire", "electrical"],
                 "leak": ["leak", "flooding", "fuel"], "overheating": ["overheat"], "low_oil_pressure": ["overheat", "general"],
                 "camera_loss": ["camera_loss"], "camera_frozen": ["camera_loss"], "camera_dark": ["camera_loss"],
                 "abnormal_motion": ["general"], "sensor_fault": ["general"], "telemetry_anomaly": ["general"]}


def pick_passages(passages: list[dict], hazard: str, k: int = 3) -> list[dict]:
    hz = hazard.replace("telemetry:", "")
    topics = HAZARD_TOPICS.get(hz, [hz])
    def tags(p: dict) -> list[str]:
        return list(p.get("hazard_types") or p.get("hazards") or [])
    hits = []
    for t in topics:
        hits += sorted((p for p in passages if t in tags(p) and p not in hits), key=lambda p: not p.get("verified"))
    return hits[:k]


CITATION = re.compile(r"\[([\w.\-:]+)\]")


def keep_given_citations(text: str, ids: set[str]) -> tuple[str, list[str]]:
    """Drop every [id] in a model's text that is not one of ``ids`` (the passages or facts it was given).
    Returns the cleaned text and the ids it did cite, in order of first use."""
    cited = [i for i in dict.fromkeys(CITATION.findall(text)) if i in ids]
    return CITATION.sub(lambda m: m.group(0) if m.group(1) in ids else "", text).strip(), cited


class Analyst:
    name = "llm"

    def __init__(self, bus, clock, settings, alarm_policy: dict[str, Any]) -> None:
        self.bus, self.clock, self.s = bus, clock, settings
        self.passages = load_passages(settings.procedures_file)
        self.q: queue.Queue = queue.Queue(maxsize=50)
        self.stats = {"cloud": 0, "local model": 0, "failed": 0}
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.s.llm_enabled:
            return
        self.bus.subscribe(T_ALERT_NEW, lambda t, a: self.q.put_nowait(a) if not self.q.full() else None, "llm.alerts")
        self._thread = threading.Thread(target=self._run, name="analyst", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                alert = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.explain(alert)
            except Exception as exc:
                self.stats["failed"] += 1
                self.last_error = str(exc)[:200]

    def _ask(self, base: str, model: str, key: str | None, messages: list[dict], max_tokens: int = 300,
             timeout: float | None = None) -> str:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        r = httpx.post(f"{base.rstrip('/')}/chat/completions", headers=headers, timeout=timeout or self.s.llm_timeout_s,
                       json={"model": model, "messages": messages, "temperature": 0.2, "max_tokens": max_tokens})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

    def _tiers(self) -> list[tuple[str, str, str, str | None]]:
        """(source, base url, model, key) in the order they are tried: the cloud model if a key is set, then the local one."""
        tiers = []
        if self.s.llm_cloud_api_key:
            tiers.append(("cloud", self.s.llm_cloud_base_url, self.s.llm_cloud_model, self.s.llm_cloud_api_key))
        tiers.append(("local model", self.s.llm_local_base_url, self.s.llm_local_model, None))
        return tiers

    def complete(self, messages: list[dict], max_tokens: int = 300, timeout: float | None = None) -> tuple[str, str, str] | None:
        """One chat completion from the first tier that answers: ``(text, source, model)``, or None when none does
        or the language model is switched off. Used by the question-and-answer panel (llm/qa.py)."""
        if not self.s.llm_enabled:
            return None
        for source, base, model, key in self._tiers():
            try:
                return self._ask(base, model, key, messages, max_tokens=max_tokens, timeout=timeout), source, model
            except Exception as exc:
                self.last_error = f"{source}: {type(exc).__name__}"
        return None

    def explain(self, alert: dict[str, Any]) -> dict[str, Any] | None:
        given = pick_passages(self.passages, alert["hazard"])
        facts = {k: alert.get(k) for k in ("hazard", "severity", "space", "camera", "sensor_id", "origin", "title",
                                            "explanation", "peak_confidence")}
        context = "\n".join(f"[{p['id']}] {p.get('title', '')}: {p.get('text', '')[:600]}" for p in given)
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": f"Alert: {json.dumps(facts)}\n\nProcedure passages:\n{context or '(none)'}"}]
        for source, base, model, key in self._tiers():
            try:
                text = self._ask(base, model, key, messages)
            except Exception as exc:
                self.last_error = f"{source}: {type(exc).__name__}"
                continue
            text, cited = keep_given_citations(text, {p["id"] for p in given})
            msg = {"id": new_id("exp"), "type": "explanation", "source": f"llm:{'cloud' if source == 'cloud' else 'local'}",
                   "ts": r3(self.clock.now()), "schema_version": "1.0", "alert_id": alert["id"], "text": text,
                   "explanation_source": source, "model": model,
                   "citations": [{"id": p["id"], "title": p.get("title"), "source": p.get("source") or p.get("sources")} for p in given
                                 if p["id"] in cited], "derived": True}
            self.stats[source] += 1
            self.bus.publish(T_EXPLANATION, msg)
            return msg
        self.stats["failed"] += 1
        return None

    def status(self) -> dict[str, Any]:
        return {"enabled": self.s.llm_enabled, "cloud_configured": bool(self.s.llm_cloud_api_key),
                "cloud_model": self.s.llm_cloud_model, "passages": len(self.passages), **self.stats,
                "last_error": self.last_error}
