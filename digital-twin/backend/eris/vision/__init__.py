"""Camera watch: detections from engine-room cameras become twin alarms.

- `cameras`  : the camera list (media/cameras.yaml).
- `confirm`  : the k-of-n rule that turns per-frame boxes into one confirmed detection.
- `detector` : runs a YOLO model over a video file and writes a detection track.
- `service`  : stores detections, opens alarms and pushes them to the dashboard.
"""

CLASSES = ("fire", "smoke", "sparks", "water", "alarm_beacon")

LABELS = {
    "fire": "Fire",
    "smoke": "Smoke",
    "sparks": "Sparks",
    "water": "Water on the plates",
    "alarm_beacon": "Alarm beacon flashing",
}
