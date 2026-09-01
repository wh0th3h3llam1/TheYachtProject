SEVERITY_ORDER = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}

# Minimum severity per type once the detector is reasonably sure.
TYPE_FLOORS = {
    "fire": (0.60, "CRITICAL"),
    "smoke": (0.70, "HIGH"),
    "overheating": (0.75, "HIGH"),
    "leak": (0.60, "MEDIUM"),
    "abnormal_motion": (0.60, "MEDIUM"),
    "person": (0.60, "MEDIUM"),
}

def _base_severity_from_confidence(confidence: float) -> str:
    if confidence < 0.60:
        return "LOW"
    if confidence < 0.75:
        return "MEDIUM"
    if confidence < 0.90:
        return "HIGH"
    return "CRITICAL"


def _max_severity(current: str, minimum: str) -> str:
    return current if SEVERITY_ORDER[current] >= SEVERITY_ORDER[minimum] else minimum


def classify_severity(anomaly_type: str, confidence: float) -> str:
    severity = _base_severity_from_confidence(confidence)
    floor = TYPE_FLOORS.get(anomaly_type.lower())
    if floor and confidence >= floor[0]:
        severity = _max_severity(severity, floor[1])
    return severity

