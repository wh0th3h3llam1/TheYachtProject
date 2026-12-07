"""The procedure library loads from data/procedures/passages and gives each hazard relevant passages."""
from eris_monitor.config import Settings
from eris_monitor.llm import load_passages, pick_passages


def test_the_procedure_library_loads_and_every_alarm_hazard_gets_passages():
    ps = load_passages(Settings().procedures_file)
    assert len(ps) >= 40
    for hazard in ("fire", "smoke", "leak", "overheating", "telemetry:overheating", "camera_loss"):
        got = pick_passages(ps, hazard)
        assert got, hazard
        assert all(p["id"] and p["text"] for p in got)
    assert "fire" in pick_passages(ps, "fire")[0]["hazard_types"]
