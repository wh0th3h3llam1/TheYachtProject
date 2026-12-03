# Camera watch

Engine-room cameras watched by a YOLO model on the boat's own computer. A confirmed detection
becomes a normal twin alarm: red band on every view, toast, chime, flashing tab title, the
camera jumps to the front, and an `event` row Claude can explain.

## Run it

```powershell
# the app on its own, no API needed (demo mode, hand-timed boxes)
cd digital-twin/web; npm install; npm run dev        # http://localhost:5173/app/

# with the API (alarms stored in Postgres, Ask the twin answers from the database)
docker compose up --build                            # http://localhost:8000/app/
```

Press **Play incident** to replay the President Eisenhower engine-room fire (28 Apr 2021).
The Simulate buttons raise a detection on the selected camera. Acknowledge stops the chime;
only **Mark resolved** clears the alarm.

## How a detection flows

1. `eris vision scan <video> --camera cam1 --model models/yolo11n-marine.pt` runs YOLO over the
   video at 8 frames a second and writes `media/tracks/cam1.json`: the boxes per frame and the
   moments the 3-of-5-frames rule confirmed a detection.
2. The dashboard plays the video and draws that frame's boxes over it. When playback reaches a
   confirmed moment it raises the alarm and posts it to `POST /api/vision/detections`.
3. The API stores it in `vision_event`, opens an `event` (`vision.fire`, subject `cam1`), and
   pushes both over the live WebSocket. One open alarm per camera and class.
4. `POST /api/vision/resolve` clears camera alarms.

For live cameras (RTSP) the same detector posts confirmed detections straight to step 3.

## The model

`yolo11n.pt` (stock COCO) cannot see fire, smoke, sparks or water, so `vision scan` refuses it.
Measured on this laptop's CPU it runs at about 83 ms a frame on the Eisenhower clip, fast enough
for 8 frames a second on one camera.

Until a fine-tuned model exists, `media/tracks/cam1.json` and `cam2.json` are **hand-timed**:
boxes placed at what the footage shows, marked `"hand_timed": true`, and the app labels them.
Train `yolo11n-marine.pt` on fire and smoke images (for example the D-Fire dataset), then run
`vision scan` on each camera to replace them.

## Footage

All four cameras are stand-ins and say so on screen. CAM 1 and CAM 2 are the main engine and
aux boiler views of the President Eisenhower CCTV recording (news footage). CAM 3 is a superyacht
engine room clip; CAM 4 is that clip mirrored.
## Results so far

| Model | Training data | Mixed test mAP50 (fire / smoke) | Eisenhower: first flash at 8.0 s | Yacht clip |
| --- | --- | --- | --- | --- |
| fire-smoke-n | D-Fire | 0.72 (0.65 / 0.79) | smoke confirmed at 21.1 s (+13.1 s), flames at 58 s | no detections |
| fire-smoke-n-v2 | D-Fire + 9,000 indoor images | 0.79 (0.74 / 0.84) | **fire confirmed at 8.9 s (+0.9 s)** | no detections |

Both scored on the same 5,182 held-out images (D-Fire and indoor test splits). The Eisenhower and
yacht clips were never used for training. Sources are in `training/SOURCES.md`.