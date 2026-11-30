# Models

Weights are not committed. Put them here:

- `yolo11n.pt`: stock Ultralytics YOLO11n (COCO). Downloads itself on first use. It cannot see fire or smoke;
  it is only useful for timing.
- `yolo11n-marine.pt`: YOLO11n fine-tuned on fire, smoke, sparks, water and alarm beacons. Not trained yet;
  see `docs/camera-watch.md`.