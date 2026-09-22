"""AI analyst: verifies a detector alert from its evidence frame and explains it to the crew.

Provider chain (first available wins, override with LLM_PROVIDER=anthropic|nebius|ollama|template):
  1. Claude via the Anthropic SDK (vision + structured JSON output). Needs credentials:
     ANTHROPIC_API_KEY, or an `ant auth login` profile.
  2. Nebius Token Factory (OpenAI-compatible API, open vision-language models such as
     Gemma 3 27B). Needs NEBIUS_API_KEY, read from the environment or backend/.env.
  3. A local Ollama model (OLLAMA_MODEL, default llama3.2-vision) for offline use at sea.
  4. Templates grounded in datasets/knowledge/yacht_safety_procedures.json.
Every result records which provider answered, so the UI never presents a template as AI.
"""

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("llm_service")

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE_FILE = REPO_ROOT / "datasets" / "knowledge" / "yacht_safety_procedures.json"
ENV_FILE = Path(__file__).resolve().parent / ".env"


def _load_env_file(path: Path = ENV_FILE):
    """Read KEY=VALUE lines from backend/.env (gitignored) without overriding real env vars."""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except OSError:
        pass


_load_env_file()

NEBIUS_BASE_URL = os.getenv("NEBIUS_BASE_URL", "https://api.tokenfactory.nebius.com/v1")
NEBIUS_MODEL = os.getenv("NEBIUS_MODEL", "google/gemma-3-27b-it")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5")
# Alert triage is latency-sensitive; low effort keeps responses fast. Raise if quality needs it.
ANTHROPIC_EFFORT = os.getenv("ANTHROPIC_EFFORT", "low")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2-vision")

SYSTEM_PROMPT = (
    "You are the AI analyst on a motor yacht's safety and surveillance system, working for the "
    "duty engineer. A classical computer-vision detector raised the alert described below. "
    "Look at the evidence frame (the detector's box is drawn on it) and the detector data, decide "
    "whether the alert looks real, and tell the crew what to do next. These detectors are simple "
    "heuristics and do produce false alarms (steam, reflections, lighting changes, crew doing normal "
    "work, on-screen overlays); say so when the image does not support the alert. "
    "Verdict rule: answer \"confirmed\" if the claimed hazard is visible anywhere in the frame, even "
    "when it is small, distant, faint or partly hidden, because missing a real fire or real smoke is far "
    "worse than an extra check. Answer \"likely_false_alarm\" only when the hazard is clearly absent or "
    "clearly explained by something harmless. Otherwise answer \"uncertain\". Keep the "
    "explanation to two sentences. Give at most four short, imperative recommended actions, and "
    "follow the safety procedure when one is provided. Never invent sensor readings that were not given."
)

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["confirmed", "uncertain", "likely_false_alarm"]},
        "explanation": {"type": "string"},
        "recommended_actions": {"type": "array", "items": {"type": "string"}},
        "severity_suggestion": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
    },
    "required": ["verdict", "explanation", "recommended_actions", "severity_suggestion"],
    "additionalProperties": False,
}

DETECTOR_DESCRIPTIONS = {
    "smoke": "moving region that became brighter and greyer than the learned background",
    "fire": "bright saturated flame-coloured pixels that flicker and overlap motion",
    "leak": "stationary dark, colourless region spreading on the floor",
    "overheating": "growing hot spot on a thermal camera",
    "abnormal_motion": "motion in a scene that is normally static, not explained by smoke/fire/person",
    "person": "OpenCV HOG pedestrian detector found an upright person",
}

TEMPLATE_EXPLANATIONS = {
    "smoke": "Camera '{camera}' shows a moving region brighter and greyer than normal, consistent with smoke or vapour ({pct}% confidence, {sev}).",
    "fire": "Camera '{camera}' shows flickering flame-coloured pixels, consistent with open flame ({pct}% confidence, {sev}).",
    "leak": "Camera '{camera}' shows a dark, colourless patch spreading on the floor, consistent with a fluid leak ({pct}% confidence, {sev}).",
    "overheating": "Thermal camera '{camera}' shows a growing hot spot, consistent with overheating ({pct}% confidence, {sev}).",
    "abnormal_motion": "Camera '{camera}' detected movement in an area that is normally still ({pct}% confidence, {sev}).",
    "person": "Camera '{camera}' detected a person in the monitored zone ({pct}% confidence, {sev}).",
}

TEMPLATE_ACTIONS = {
    "smoke": ["Send a crew member to visually check the space", "Locate the source: generator, engine, electrical panel", "Prepare portable extinguisher and be ready to shut down ventilation"],
    "fire": ["Raise the fire alarm and alert all crew", "Shut down engines, fuel supply and ventilation to the space", "Fight the fire only if it is small and you have a clear escape route"],
    "leak": ["Inspect hoses, fittings and seals near the patch", "Identify the fluid (fuel, oil, coolant, water)", "Isolate the source and contain the spill with absorbent pads"],
    "overheating": ["Reduce engine load", "Check coolant flow, raw-water intake and strainer", "Confirm temperature on the engine gauges"],
    "abnormal_motion": ["Review the live feed", "Check for loose equipment or vibration", "Confirm whether crew are working in the space"],
    "person": ["Verify the person is authorised crew", "If not, alert the captain and secure access points", "Keep the camera on the person and log the time"],
}


@lru_cache(maxsize=1)
def _knowledge() -> dict:
    try:
        data = json.loads(KNOWLEDGE_FILE.read_text(encoding="utf-8"))
        return {p.get("anomaly_type"): p for p in data.get("procedures", []) if p.get("anomaly_type")}
    except (OSError, ValueError):
        return {}


def reload_knowledge():
    _knowledge.cache_clear()


def procedure_for(anomaly_type: str) -> dict | None:
    kb = _knowledge()
    if anomaly_type in kb:
        return kb[anomaly_type]
    if anomaly_type == "smoke" and "fire" in kb:
        return kb["fire"]
    if anomaly_type == "leak" and "bilge_high_water" in kb:
        return kb["bilge_high_water"]
    return None


# --------------------------------------------------------------------------- providers

_anthropic_disabled_reason: str | None = None


def _anthropic_client():
    import anthropic  # imported lazily so the app runs without the SDK installed

    return anthropic.Anthropic(timeout=30.0, max_retries=1)


def _anthropic_credentials_present() -> bool:
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN") or os.getenv("ANTHROPIC_PROFILE"):
        return True
    # `ant auth login` stores profiles here; the SDK picks them up without env vars.
    return (Path.home() / ".config" / "anthropic").exists()


@lru_cache(maxsize=1)
def _ollama_available() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=0.5) as resp:
            return resp.status == 200
    except (OSError, urllib.error.URLError):
        return False


_nebius_disabled_reason: str | None = None


def provider_status() -> dict:
    forced = os.getenv("LLM_PROVIDER", "auto").lower()
    if forced in ("auto", "anthropic") and _anthropic_disabled_reason is None and _anthropic_credentials_present():
        return {"provider": "anthropic", "model": ANTHROPIC_MODEL, "available": True, "reason": "Anthropic credentials found"}
    if forced in ("auto", "nebius") and _nebius_disabled_reason is None and os.getenv("NEBIUS_API_KEY"):
        return {"provider": "nebius", "model": NEBIUS_MODEL, "available": True, "reason": "Nebius Token Factory key found"}
    if forced in ("auto", "ollama") and _ollama_available():
        return {"provider": "ollama", "model": OLLAMA_MODEL, "available": True, "reason": f"Ollama reachable at {OLLAMA_URL}"}
    reason = _anthropic_disabled_reason or _nebius_disabled_reason or "No Anthropic or Nebius key and no local Ollama server"
    return {"provider": "template", "model": None, "available": False, "reason": reason}


def _context_text(anomaly_type, severity, confidence, camera_id, zone, context, procedure) -> str:
    context = context or {}
    lines = [
        f"Alert type: {anomaly_type} ({DETECTOR_DESCRIPTIONS.get(anomaly_type, 'detector')})",
        f"Detector confidence: {confidence:.2f}; rule-based severity: {severity}",
        f"Camera: {camera_id}; zone: {zone or 'unknown'}",
    ]
    if context.get("start_s") is not None:
        lines.append(f"Seen from {context.get('start_s')} s to {context.get('end_s')} s of {context.get('video_filename', 'the feed')}")
    if context.get("bbox"):
        lines.append(f"Detector box (x, y, w, h): {context['bbox']}")
    if context.get("source") == "simulation":
        lines.append("Note: this alert was raised by a crew drill / simulation button, not by a camera.")
    if procedure:
        steps = "; ".join(procedure.get("immediate_actions", [])[:6])
        source = ", ".join(s.get("publisher") or s.get("title", "") for s in procedure.get("sources", [])[:2])
        lines.append(f"Safety procedure '{procedure.get('title', anomaly_type)}' ({source}): {steps}")
    return "\n".join(lines)


def _image_block(evidence_path: str | None):
    if not evidence_path or not Path(evidence_path).exists():
        return None
    data = base64.standard_b64encode(Path(evidence_path).read_bytes()).decode("utf-8")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _call_anthropic(prompt_text: str, evidence_path: str | None) -> dict:
    global _anthropic_disabled_reason
    import anthropic

    content = []
    image = _image_block(evidence_path)
    if image:
        content.append(image)
    content.append({"type": "text", "text": prompt_text})

    try:
        response = _anthropic_client().beta.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": ANTHROPIC_EFFORT, "format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}},
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
        _anthropic_disabled_reason = f"Anthropic credentials rejected: {type(exc).__name__}"
        raise
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    text = next(b.text for b in response.content if b.type == "text")
    parsed = json.loads(text)
    parsed["model"] = response.model
    return parsed


JSON_INSTRUCTION = (
    "\n\nRespond with a single JSON object with keys: verdict (confirmed | uncertain | "
    "likely_false_alarm), explanation, recommended_actions (array of strings), "
    "severity_suggestion (low | medium | high | critical)."
)


def _parse_json_lenient(text: str) -> dict:
    """Parse model JSON; tolerate ```json fences or stray text around the object."""
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def _http_post_json(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _call_nebius(prompt_text: str, evidence_path: str | None) -> dict:
    """Nebius Token Factory: OpenAI-compatible chat completions with an image and a JSON schema."""
    global _nebius_disabled_reason
    content = []
    if evidence_path and Path(evidence_path).exists():
        data = base64.standard_b64encode(Path(evidence_path).read_bytes()).decode("utf-8")
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}})
    # Open models under schema-constrained decoding can pad with whitespace until they hit
    # max_tokens unless the prompt also asks for JSON explicitly.
    content.append({"type": "text", "text": prompt_text + JSON_INSTRUCTION})
    body = {
        "model": NEBIUS_MODEL,
        "max_tokens": 1200,
        "temperature": 0.2,
        "response_format": {"type": "json_schema", "json_schema": {"name": "alert_review", "schema": RESPONSE_SCHEMA}},
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
    }
    try:
        payload = _http_post_json(
            f"{NEBIUS_BASE_URL}/chat/completions", body,
            {"Authorization": f"Bearer {os.environ['NEBIUS_API_KEY']}"}, timeout=45,
        )
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            _nebius_disabled_reason = f"Nebius key rejected (HTTP {exc.code})"
        raise
    parsed = _parse_json_lenient(payload["choices"][0]["message"]["content"])
    parsed["model"] = payload.get("model", NEBIUS_MODEL)
    return parsed


def _call_ollama(prompt_text: str, evidence_path: str | None) -> dict:
    message = {"role": "user", "content": prompt_text + JSON_INSTRUCTION}
    if evidence_path and Path(evidence_path).exists():
        message["images"] = [base64.standard_b64encode(Path(evidence_path).read_bytes()).decode("utf-8")]
    body = json.dumps({
        "model": OLLAMA_MODEL, "stream": False, "format": RESPONSE_SCHEMA,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, message],
    }).encode("utf-8")
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    parsed = _parse_json_lenient(payload["message"]["content"])
    parsed["model"] = OLLAMA_MODEL
    return parsed


def _template(anomaly_type, severity, confidence, camera_id, procedure) -> dict:
    explanation = TEMPLATE_EXPLANATIONS.get(
        anomaly_type, "Camera '{camera}' raised an unclassified anomaly ({pct}% confidence, {sev})."
    ).format(camera=camera_id, pct=round(confidence * 100, 1), sev=severity.upper())
    actions = (procedure or {}).get("immediate_actions") or TEMPLATE_ACTIONS.get(
        anomaly_type, ["Inspect the area and confirm what the camera shows"]
    )
    if procedure:
        explanation += " Recommended steps follow the crew safety procedure on file."
    return {"verdict": None, "explanation": explanation, "recommended_actions": list(actions)[:5]}


def format_actions(actions) -> str:
    return "\n".join(f"{i}. {a.strip()}" for i, a in enumerate(actions, 1) if a and a.strip())


def analyze_alert(anomaly_type: str, severity: str, confidence: float, camera_id: str,
                  zone: str | None = None, evidence_path: str | None = None, context: dict | None = None) -> dict:
    """Returns explanation, recommended_action, verdict, provider, model, status, latency_ms."""
    procedure = procedure_for(anomaly_type)
    status = provider_status()
    prompt_text = _context_text(anomaly_type, severity, confidence, camera_id, zone, context, procedure)
    started = time.perf_counter()

    result, provider, error = None, status["provider"], None
    if provider == "anthropic":
        try:
            result = _call_anthropic(prompt_text, evidence_path)
        except Exception as exc:  # any API/parse failure degrades to the next provider
            error = f"anthropic: {type(exc).__name__}: {exc}"[:300]
            log.warning("Claude analysis failed, falling back: %s", error)
            provider = "nebius" if os.getenv("NEBIUS_API_KEY") and _nebius_disabled_reason is None else (
                "ollama" if _ollama_available() else "template")
    if result is None and provider == "nebius":
        try:
            result = _call_nebius(prompt_text, evidence_path)
        except Exception as exc:
            error = (error + " | " if error else "") + f"nebius: {type(exc).__name__}: {exc}"[:300]
            log.warning("Nebius analysis failed, falling back: %s", error)
            provider = "ollama" if _ollama_available() else "template"
    if result is None and provider == "ollama":
        try:
            result = _call_ollama(prompt_text, evidence_path)
        except Exception as exc:
            error = (error + " | " if error else "") + f"ollama: {type(exc).__name__}: {exc}"[:300]
            provider = "template"
    if result is None:
        provider = "template"
        result = _template(anomaly_type, severity, confidence, camera_id, procedure)

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    return {
        "explanation": result.get("explanation", "").strip(),
        "recommended_action": format_actions(result.get("recommended_actions", [])),
        "verdict": result.get("verdict"),
        "severity_suggestion": result.get("severity_suggestion"),
        "provider": provider,
        "model": result.get("model") if provider != "template" else None,
        "status": "done" if provider != "template" else "fallback",
        "latency_ms": latency_ms,
        "error": error,
    }


def generate_explanation(anomaly_type: str, severity: str, confidence: float, camera_id: str) -> tuple[str, str]:
    """Backwards-compatible wrapper used by older code paths."""
    result = analyze_alert(anomaly_type, severity, confidence, camera_id)
    return result["explanation"], result["recommended_action"]
