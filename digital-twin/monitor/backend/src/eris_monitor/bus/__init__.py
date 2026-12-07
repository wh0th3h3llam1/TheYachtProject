from .base import Bus, InProcBus, topic_matches
from .mqtt import MqttBus

__all__ = ["Bus", "InProcBus", "MqttBus", "topic_matches", "make_bus"]


def make_bus(settings, client_id: str = "eris_monitor") -> Bus:
    if settings.bus == "mqtt":
        return MqttBus(settings.mqtt_host, settings.mqtt_port, client_id=client_id)
    return InProcBus(threaded=True)
