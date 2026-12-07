"""vessel.yaml is checked at start-up."""
from eris_monitor.config import Settings
from eris_monitor.registry import Vessel, load_vessel, validate_vessel


def test_the_shipped_vessel_file_is_valid():
    v = load_vessel(Settings().vessel_file)
    assert v.cameras and v.sensors and not validate_vessel(v)


def test_configuration_mistakes_are_reported():
    v = Vessel(spaces=[{"id": "er"}], cameras=[{"id": "c1", "space": "nowhere", "source": {"type": "file"}}],
               sensors=[{"id": "c1", "space": "er"}], operators=[{"id": "x", "pin": "12"}])
    p = " | ".join(validate_vessel(v))
    assert "unknown space" in p and "no path" in p and "4 digits" in p
