# The Yacht Project

**Engine-room monitoring and a digital twin for M/Y Eris**

San José State University · CMPE 295A/B · Master's project

An engine-room alarm tells the crew that something changed. Deciding how to respond also requires knowing which compartment is affected, what the camera saw, and whether the machinery readings agree. This project brings those observations into one incident record. An operator can inspect the footage and readings, acknowledge the alarm, and return to the evidence after the incident is resolved.

We tested two early-warning cases. On a held-out recording of the *President Eisenhower* engine-room fire, the camera-watch model confirmed fire **0.9 seconds after the first visible flash**. In a simulated cooling-water blockage, telemetry gave **95 seconds of warning before a fixed alarm limit was reached**. The first result measures detection on one recording. The second measures lead time in a repeatable engine simulation. [Evaluation and results](#evaluation-and-results)

![M/Y Eris control room at normal operation, with the 3D vessel between seven engine-room readings and four camera views](digital-twin/docs/screenshots/control-room.webp)

*The integrated control room during a local demonstration. Engine readings come from the simulator. The camera views use recordings and an illustrated thermal feed.*

## Run the camera demo

The shortest path from a fresh clone uses the committed clips and detection tracks. It requires **Node.js 22.12+** and npm. It runs without Python, a database, model weights, or an API key.

```sh
cd digital-twin/web
npm ci
npm run dev
```

1. Open [the camera watch](http://localhost:5173/app/) and select **Cameras → Single → Play incident**. If Vite assigns a different port, use the address it prints with `/app/`.
2. Watch CAM 1. The first visible flash is at **8.0 s** in the recording and the fire confirmation is at **8.9 s**. The overlay identifies the detection and the red alarm band names the affected compartment. **Acknowledge** silences the chime. **Mark resolved** clears the alarm.
3. Switch to **Bridge**. Compare **At anchor**, **Cruise**, **Full ahead**, and **Inject fault** to see how engine gauges, power, trends, and events respond to simulated conditions.

![Camera watch replay showing a confirmed fire on CAM 1, a 0.9-second detection delay, and the alarm acknowledgement control](digital-twin/docs/screenshots/camera-watch.webp)

*Camera watch at the start of the recorded incident. The view draws saved YOLO detections over the video. The response clock measures playback time from the first visual sign. Crew response time is a separate measurement.*

## From observation to incident

| Component | What it does |
| --- | --- |
| **Bridge and data platform** | The 3D Bridge displays propulsion, tanks, generators, batteries, trim, and recent events. FastAPI accepts Signal K updates, CSV backfill, or simulator readings. It validates point names, stores known readings in SI units in PostgreSQL, and keeps unknown paths in a quarantine table for inspection. The pipeline derives values such as fuel endurance and range, applies alarm rules, and streams updates to the Bridge. |
| **Camera watch** | A local YOLO11n scan produces per-frame boxes and timestamps. The Eris camera watch confirms a class when it appears in **three of the last five sampled frames** on the same camera. With the Eris API connected, the service records the detection and opens one alarm per camera and class. The browser demo replays those same observations from the saved tracks. |
| **Integrated control room** | A separate Python service runs ONNX inference on video frames and watches camera health. Its telemetry model estimates how sensor readings should change with engine load. Confirmed events produce a durable SQLite alert and linked evidence. The operator can inspect the incident in the control room, see its ID in the camera-watch event log, and review the snapshot or clip in the console. |
| **Explanations and operator decisions** | The monitor saves the alarm before asking for an explanation. Its read-only **Ask** feature cites incident facts and procedure passages and can retrieve answers locally. A separate policy engine checks signed observations, their age and independence, and required operator approvals. Actuator commands in this project are simulated. |

<details>
<summary>View the Bridge instruments at cruise</summary>

![Eris Bridge in cruise mode with port and starboard engine gauges, tank levels, generator and battery readings, time-series plots, and the event log](digital-twin/docs/twin-cruise.png)

*The Bridge groups vessel-wide instruments around the 3D hull. The control room above focuses on the monitored compartments and their incidents.*

</details>

## Evaluation and results

### Fire and smoke on the camera-watch replay

We trained a YOLO11n baseline on D-Fire, then added approximately 9,000 indoor training images for round two. Both models were evaluated on the **same 5,182 held-out images**. The incident and comparison yacht recordings were reserved for testing. mAP50 measures object-detection performance at a bounding-box overlap threshold of 0.5. [Training data and credits](digital-twin/training/SOURCES.md) · [Camera-watch results](digital-twin/docs/camera-watch.md#results-so-far)

| Camera-watch model | Overall mAP50 | Fire / smoke mAP50 | First confirmation after the flash | Comparison yacht clip |
| --- | ---: | ---: | --- | --- |
| D-Fire baseline | 0.72 | 0.65 / 0.79 | Smoke at +13.1 s | No detections |
| D-Fire + indoor images | **0.79** | **0.74 / 0.84** | **Fire at +0.9 s** | No detections |

### Choosing the control-room detector

How often does a normal clip raise an alarm? To answer that question, we evaluated the control-room detectors on video as well as still images. The video benchmark covered **143 clips**, including 94 positive clips and 49 negatives. The table shows the detector operating alone. Each negative clip counts once if it raises any alarm.

| ONNX detector | Positive clips detected (of 94) | Negative clips with alarms (of 49) |
| --- | ---: | ---: |
| D-Fire baseline · active | 61 | 4 |
| Indoor-trained candidate | 69 | 8 |
| Hard-negative candidate | 64 | 4 |

The indoor candidate found eight more positive clips and raised alarms on four more negative clips. The hard-negative candidate missed the project's separate recall requirement. The control room therefore uses the D-Fire baseline, while the camera-watch replay uses round two’s saved tracks. [Model selection record](digital-twin/monitor/models/registry.json) · [Baseline benchmark](digital-twin/monitor/ml/evaluation/video_benchmark_fs-v1-dfire.json) · [Indoor benchmark](digital-twin/monitor/ml/evaluation/video_benchmark_fs-v2-indoor.json) · [Hard-negative benchmark](digital-twin/monitor/ml/evaluation/video_benchmark_fs-v3-hardneg.json)

### Early warning from machinery telemetry

In the blocked-strainer test, the simulated engine held 60% load while a restriction developed in the raw-water cooling circuit. The monitor recorded an anomaly **20 s** after fault injection. The first fixed-limit alarm followed at **115 s**, giving **95 s of lead time** in this scenario. Once the monitor environment is installed, run the test from the repository root to print both timestamps. [Telemetry test](digital-twin/monitor/backend/tests/test_telemetry.py)

```sh
python -m pytest -q -s digital-twin/monitor/backend/tests/test_telemetry.py::test_a_blocked_strainer_is_flagged_as_unusual_before_the_coolant_reaches_its_limit
```

## Run the integrated system

The camera demo above is self-contained. To run inference and inspect persistent incidents, use **Python 3.12**, the built web app, and the team's local model and recording bundle. The setup guide covers installation and the SHA-256 check for all 11 local assets. From the repository root, with the environment active and assets provisioned, start the service as follows. [Setup and asset preparation](digital-twin/monitor/README.md#prepare-another-checkout) · [Asset manifest](digital-twin/monitor/local-assets.json)

```sh
python -m eris_monitor.cli serve --project
```

Open [Control room](http://127.0.0.1:8600/control-room/), sign in with a [demo operator](digital-twin/monitor/config/vessel.yaml), and choose the *President Eisenhower* recording under **Demo**. The local detector processes the video pixels. Open [Camera watch](http://127.0.0.1:8600/app/) to find the incident in its event log. Acknowledge it, then inspect the evidence and resolve it in the [operator console](http://127.0.0.1:8600/console). The saved record and evidence survive a restart.

For the PostgreSQL-backed Bridge, append `--with-twin-api` and supply `DATABASE_URL`. The Eris API then runs under `/eris/api/`. Alternatively, from `digital-twin/`, `docker compose up --build` starts the Eris API, simulator, and TimescaleDB for the Bridge at [localhost:8000/twin/](http://localhost:8000/twin/). The backend guide covers Signal K ingest, historical queries, CSV backfill, and optional Claude queries against the database. [Eris API and configuration](digital-twin/backend/README.md)

## Verification and scope

- **Software verification.** The integrated version passed 158 monitoring tests with SQLite, 18 Eris backend tests with a disposable PostgreSQL database, and the dashboard production build. A browser check followed one recorded incident through acknowledgement, resolution, reload, and restart and verified that its ID and evidence persisted. [Verification record](digital-twin/monitor/README.md#what-was-verified-locally)
- **Test environments.** The monitoring suite runs against temporary SQLite databases. The Eris database suite resets its test schema on each run. Set `TEST_DATABASE_URL` to a dedicated disposable PostgreSQL database before running that suite. [Monitoring tests](digital-twin/monitor/backend/tests) · [Eris tests](digital-twin/backend/tests)
- **Field validation.** The results cover recorded video and simulated machinery. On-vessel camera placement, lighting, sensor calibration, and crew response remain open validation questions. Fire and smoke are the trained camera-watch classes. Beacon, spark, and water buttons in that view simulate alarms. The ARC Gloria historical import is a design for future work. [Camera definitions](digital-twin/media/cameras.yaml) · [Gloria import plan](digital-twin/docs/gloria-data-import-plan.md)

## Repository guide

| Directory | Contents |
| --- | --- |
| [digital-twin](digital-twin/) | Current project, including the scroll-driven homepage, [Bridge](digital-twin/twin/), and [React camera watch](digital-twin/web/) |
| [digital-twin/backend/eris](digital-twin/backend/eris/) | Signal K ingest, storage, derived values, alarm rules, anomaly detection, vision events, and read-only AI tools |
| [digital-twin/monitor](digital-twin/monitor/) | Integrated control room, perception, telemetry simulation, incident storage, evidence, policy checks, and operator console |
| [digital-twin/training](digital-twin/training/) and [digital-twin/monitor/ml](digital-twin/monitor/ml/) | Dataset preparation, training, calibration, and recorded evaluation outputs |
| [backend](backend/), [frontend](frontend/), and [meetings](meetings/) | Original FastAPI/React prototype and course meeting notes |

## Team and references

Aarsh Ajay Sheth, Deven Jaimin Desai, Kenil Himmatbhai Vaghasiya, and Yug Harshadkumar Patel developed this project under the supervision of Prof. Andrew H. Bond in the Department of Computer Engineering at San José State University.

- The M/Y Eris reference project supplies the point schema (CC BY 4.0) and battery-management logic (MIT). [Eris reference repository](https://github.com/ahb-sjsu/eris)
- The National Transportation Safety Board documented the April 28, 2021 engine-room fire aboard the containership *President Eisenhower*. Its investigation provides the incident context for the held-out replay. [NTSB investigation and report](https://www.ntsb.gov/investigations/Pages/DCA21FM026.aspx)
- The training and footage inventories credit D-Fire, the indoor dataset authors, and the providers of the demonstration recordings. [Training sources and licences](digital-twin/training/SOURCES.md) · [Control-room footage credits](digital-twin/monitor/data/cctv/README.md)
