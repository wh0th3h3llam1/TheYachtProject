"""Run from backend/:  .venv\\Scripts\\python.exe -m pytest -q tests"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
sys.path.insert(0, str(BACKEND))

import llm_service  # noqa: E402
from vision.pipeline import analyze_video  # noqa: E402

REAL_SMOKE = BACKEND / "sample_videos" / "WhatsApp Video 2026-05-08 at 12.45.18.mp4"
SYNTHETIC = REPO / "datasets" / "synthetic" / "clips"


# ----------------------------------------------------------------- vision

@pytest.mark.skipif(not REAL_SMOKE.exists(), reason="sample video missing")
def test_real_smoke_clip_raises_smoke_and_nothing_else():
    result = analyze_video(REAL_SMOKE, enable_person=True)
    types = [e["event_type"] for e in result["events"]]
    assert "smoke" in types
    assert not {"fire", "leak", "overheating"} & set(types)
    smoke = next(e for e in result["events"] if e["event_type"] == "smoke")
    assert smoke["confidence"] >= 0.8
    assert 2.0 <= smoke["start_s"] <= 4.5  # the generator starts puffing around 3 s


@pytest.mark.parametrize("clip", ["hardneg_lighting.mp4", "hardneg_orange_static.mp4", "normal_1.mp4"])
def test_negative_clips_raise_no_events(clip):
    path = SYNTHETIC / clip
    if not path.exists():
        pytest.skip("synthetic clips not generated")
    assert analyze_video(path)["events"] == []


def test_thermal_clip_reports_overheating_not_smoke():
    path = SYNTHETIC / "thermal_overheat_2.mp4"
    if not path.exists():
        pytest.skip("synthetic clips not generated")
    types = [e["event_type"] for e in analyze_video(path)["events"]]
    assert types == ["overheating"]


# ----------------------------------------------------------------- AI analyst

def _fake_response(payload: dict, stop_reason: str = "end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        model="claude-opus-5-5",
        content=[SimpleNamespace(type="text", text=json.dumps(payload))],
    )


class _FakeClient:
    def __init__(self, response):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self._response = response

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._response


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Tests never call a real model API, even when backend/.env holds a key."""
    def refuse(*args, **kwargs):
        raise AssertionError("tests must not make real HTTP calls")
    monkeypatch.setattr(llm_service, "_http_post_json", refuse)
    monkeypatch.setattr(llm_service, "_ollama_available", lambda: False)


@pytest.fixture
def anthropic_on(monkeypatch):
    monkeypatch.setattr(llm_service, "_anthropic_disabled_reason", None)
    monkeypatch.setattr(llm_service, "_anthropic_credentials_present", lambda: True)
    monkeypatch.delenv("NEBIUS_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "auto")


def test_claude_path_sends_image_and_parses_structured_output(anthropic_on, monkeypatch, tmp_path):
    evidence = tmp_path / "frame.jpg"
    evidence.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    fake = _FakeClient(_fake_response({
        "verdict": "confirmed",
        "explanation": "White smoke rising from the generator housing.",
        "recommended_actions": ["Send crew to inspect", "Prepare extinguisher"],
        "severity_suggestion": "high",
    }))
    monkeypatch.setattr(llm_service, "_anthropic_client", lambda: fake)

    result = llm_service.analyze_alert("smoke", "high", 0.9, "engine_room_cam_1", "engine_room", str(evidence))

    assert result["provider"] == "anthropic" and result["status"] == "done"
    assert result["verdict"] == "confirmed"
    assert result["recommended_action"] == "1. Send crew to inspect\n2. Prepare extinguisher"
    call = fake.calls[0]
    assert call["model"] == llm_service.ANTHROPIC_MODEL
    assert call["fallbacks"] == "default"
    assert call["output_config"]["format"]["type"] == "json_schema"
    content = call["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"


def test_refusal_falls_back_to_grounded_template(anthropic_on, monkeypatch):
    fake = _FakeClient(_fake_response({}, stop_reason="refusal"))
    monkeypatch.setattr(llm_service, "_anthropic_client", lambda: fake)

    result = llm_service.analyze_alert("fire", "critical", 0.88, "engine_room_cam_1")

    assert result["provider"] == "template" and result["status"] == "fallback"
    assert result["verdict"] is None
    assert result["recommended_action"].startswith("1. ")
    assert "declined" in (result["error"] or "")


def test_nebius_path_sends_image_and_json_schema(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "nebius")
    monkeypatch.setenv("NEBIUS_API_KEY", "test-key")
    monkeypatch.setattr(llm_service, "_nebius_disabled_reason", None)
    captured = {}

    def fake_post(url, body, headers, timeout):
        captured.update(url=url, body=body, headers=headers)
        return {"model": "google/gemma-3-27b-it", "choices": [{"message": {"content": json.dumps({
            "verdict": "likely_false_alarm",
            "explanation": "Orange paint on a static machine part, no flames.",
            "recommended_actions": ["Check the live feed", "Mark as false alarm"],
            "severity_suggestion": "low",
        })}}]}

    monkeypatch.setattr(llm_service, "_http_post_json", fake_post)
    evidence = tmp_path / "frame.jpg"
    evidence.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

    result = llm_service.analyze_alert("fire", "critical", 0.9, "engine_room_cam_1", "engine_room", str(evidence))

    assert result["provider"] == "nebius" and result["status"] == "done"
    assert result["verdict"] == "likely_false_alarm"
    assert captured["url"].endswith("/chat/completions")
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["body"]["response_format"]["type"] == "json_schema"
    assert captured["body"]["messages"][1]["content"][0]["type"] == "image_url"


def test_template_used_when_no_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "template")
    result = llm_service.analyze_alert("leak", "medium", 0.7, "bilge_cam_1")
    assert result["provider"] == "template"
    assert "leak" in result["explanation"].lower()
