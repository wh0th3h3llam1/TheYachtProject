# Agent handoff: The Yacht Project

Read this first if you are an AI agent (Claude Code, Cursor, Codex or similar) picking up work in this repo.
It covers what the project is, where things live, how to run them, what is finished, what is in flight,
and the rules the owner has set. Last updated 7 Dec 2026.

## 1. What this is

The Yacht Project is a master's project: a digital twin and monitoring system for a motor yacht's engine room.
The reference vessel is **M/Y Eris**, from the professor's repo [ahb-sjsu/eris](https://github.com/ahb-sjsu/eris)
(point schema, hull offsets, BMS logic). The system has four parts:

1. **Bridge twin**: a 3D dashboard of the yacht with engine gauges, tanks, gensets, batteries and trim.
2. **Data platform**: Signal K ingest, PostgreSQL or TimescaleDB storage, derived values, alarm rules,
   anomaly detection, and Claude answering questions from the database.
3. **Camera watch**: engine-room cameras watched by a locally run YOLO11 model that detects fire, smoke,
   alarm beacons, sparks and water, and raises twin alarms.
4. **Homepage**: a scroll-driven 3D yacht landing page.

The point the project argues, using the President Eisenhower engine-room fire (28 Apr 2021) as the case: crews
realise too late that an alarm is real. The twin should detect the first visual sign within about a second
and push fuel shutoff, air shutoff and CO₂ release.

## 2. Repository layout

| Path | What it is |
| --- | --- |
| `backend/`, `frontend/` | The original team prototype (FastAPI + SQLAlchemy + OpenCV, React 18 + Vite). Leave it alone unless asked. |
| `meetings/` | Official meeting notes for the course. Don't edit. |
| `digital-twin/` | All current work. Kept in a subfolder so the prototype above is untouched. |
| `digital-twin/index.html` | Homepage, static, no build. three.js, GSAP and Lenis from CDNs. |
| `digital-twin/twin/index.html` | Bridge twin dashboard, one self-contained file. Runs a browser simulation when no API is found. |
| `digital-twin/backend/eris/` | Python data platform (package `eris-twin`, CLI `eris`). See `digital-twin/backend/README.md`. |
| `digital-twin/backend/eris/vision/` | Camera watch backend: camera list, YOLO detector, 3-of-5-frames confirm rule, service. |
| `digital-twin/backend/eris/migrations/` | `001_init.sql`, `002_timescale.sql`, `003_vision.sql`. Run on API startup. |
| `digital-twin/backend/eris/vendor/` | `points.yaml` (CC BY 4.0) and `bms.py` (MIT) from ahb-sjsu/eris. **Never modify.** |
| `digital-twin/backend/tests/` | pytest: pipeline, units, AI (fake client), vision. |
| `digital-twin/web/` | React 19 + TypeScript + Vite + Tailwind 4 + shadcn app, served at `/app/`. The shell around the Bridge, plus the Cameras view. |
| `digital-twin/media/` | Camera clips, posters, `cameras.yaml`, and `tracks/cam*.json` (per-frame detection tracks). |
| `digital-twin/training/` | YOLO dataset prep (`prep_dfire.py`, `prep_v2.py`), `train.py`, dataset yamls, `SOURCES.md` (dataset credits). |
| `digital-twin/models/` | YOLO weights. **Not committed.** They live only on the owner's machine. |
| `digital-twin/docs/` | `camera-watch.md` (results table), `gloria-data-import-plan.md`, `test-footage.md`, `real-data-sources.md`. |
| `digital-twin/Dockerfile`, `docker-compose.yml` | One image: builds the web app, then runs the API serving `/`, `/twin/`, `/app/`, `/media`. Compose adds TimescaleDB. |
| `digital-twin/render.yaml`, `netlify.toml` | Hosting configs (Render service `theyachtproject`, database `theyachtproject-db`). |

### Web app pieces (`digital-twin/web/src`)

- `App.tsx`: the shell, with Bridge / Cameras tabs and the **Ask the twin** button at the top right (`/` also opens it).
- `components/views.tsx`: Cameras view (single and grid layouts), Bridge view (the existing `twin/` page in a frame, plus a small camera window).
- `components/camera-feed.tsx`: video with the boxes drawn from `media/tracks/*.json`.
- `components/alarm-band.tsx`: red band with a running clock on every view. Acknowledge stops the chime; only **Mark resolved** clears it.
- `components/ask-sheet.tsx`: slide-over chat to `/api/ask`.
- `components/panels.tsx`: response clock, shutoff steps, event log, detector status.
- `store.ts`: zustand state. `lib/api.ts` talks to the API and falls back to demo mode when it isn't running.

UI stack: shadcn/ui as the single component system, Magic UI and the SmoothUI stepper on top,
thinking-orbs for loading and AI states, Sonner for toasts, Motion and NumberFlow for animation.
Arc UI was rejected as inconsistent. Use these components rather than adding a new library.

## 3. Branches

| Branch | State |
| --- | --- |
| `master` | The original prototype. **Do not touch it.** The owner said master stays separate. |
| `develop` | Integration branch. Contains the `digital-twin/` platform (PR #1, merged). |
| `gloria-data-import` | Merged into develop through PR #1. Done. |
| `video-anomaly` | Camera watch and YOLO training, 3 commits on top of develop. Pushed. **No PR yet.** |

Local worktrees on the owner's Windows machine: `D:\Code\TheYachtProject` (master),
`D:\Code\TheYachtProject-gloria` (gloria-data-import), `D:\Code\TheYachtProject-video` (video-anomaly).
New work goes on a new branch cut from `develop` (or from `video-anomaly` if it builds on the camera watch).

## 4. How to run

The owner's machine: Windows, Node 22, Python 3.13, RTX 4070 with CUDA PyTorch in the backend venv.
There is **no Docker and no PostgreSQL** on it, so the app normally runs in demo mode there.

```powershell
# Camera watch app alone (demo mode, no API): http://localhost:5173/app/
cd digital-twin\web; npm install; npm run dev

# Full stack (needs Docker): http://localhost:8000/twin/ and /app/
cd digital-twin; docker compose up --build

# API without Docker, against any PostgreSQL 14+
cd digital-twin\backend; python -m venv .venv; .venv\Scripts\activate; pip install -e ".[test,vision]"
$env:DATABASE_URL="postgresql://eris:eris@localhost:5432/eris"; $env:SIMULATE="1"; uvicorn eris.api:app --port 8000
```

Checks:

```powershell
cd digital-twin\web; npx tsc -b; npm run lint
cd digital-twin\backend; $env:TEST_DATABASE_URL="postgresql://eris:eris@localhost:5432/eris_test"; pytest -q
```

The database tests wipe the test database on every run and need Postgres, so they have only run where Postgres exists.
The AI tests use a fake client and never call the API.

Useful CLI commands (`python -m eris.cli` or `eris`): `api`, `simulate --scenario cruise|anchor|full|fault`,
`backfill data.csv`, `points`, and `vision scan <video> --camera cam1 --model ..\models\fire-smoke-n-v2.pt`.

Key environment variables: `DATABASE_URL`, `SIMULATE`, `SIM_SCENARIO`, `SIGNALK_URL`, `INGEST_TOKEN`,
`ANTHROPIC_API_KEY` (AI is off without it, everything else works), `ERIS_AI_MODEL` (default `claude-opus-5-5`).
The full list is in `digital-twin/backend/README.md`.

## 5. Data conventions

- Paths come from `points.yaml` (Signal K style, for example `propulsion.port.rpm`). Values are **SI on the wire**
  (K, Pa, m/s, ratio 0 to 1) and converted to °F, psi, kn and % only for display.
- A reading on a path not in the schema goes to the `quarantine` table, never silently dropped.
- Alarm rules live in `eris/rules.py`. Battery rules are the professor's `bms.py`, unchanged.
- Anomalies: per path and per RPM band Welford baselines, flagged when |z| > 4 holds for 5 samples.
- Vision: a detection is confirmed when it appears in 3 of 5 frames. A confirmed detection is stored in
  `vision_event` and opens a normal twin `event` (`vision.fire`, subject `cam1`), one open alarm per camera and class.

## 6. Current state

### Done

- Data platform, Bridge twin, homepage, Docker and Render configs (on develop).
- Camera watch app in the chosen "V2" design, with Play incident, Simulate buttons, grid, alarm band, chime,
  flashing tab title, alarm camera jumping to the front, and Ask the twin (on video-anomaly).
- YOLO11n trained locally in two rounds. Results on the same 5,182 held-out images:

| Model | Training data | mAP50 (fire / smoke) | Eisenhower: flash to alarm | Yacht clip |
| --- | --- | --- | --- | --- |
| `fire-smoke-n` | D-Fire (21,527 images, CC0) | 0.72 (0.65 / 0.79) | 13.1 s (smoke) | no detections |
| `fire-smoke-n-v2` | D-Fire + about 9,000 indoor images (CC BY 4.0) | 0.79 (0.74 / 0.84) | **0.9 s (fire)** | no detections |

  The app plays round two's tracks. The Eisenhower and yacht clips were never used for training: keep it that way.
- About 40 candidate test videos listed in `digital-twin/docs/test-footage.md`. None downloaded yet.

### Not done or in flight

1. **Alarm beacon class** (priority 3 of 3). Plan: Roboflow warning-light sets, plus frames from beacon videos
   auto-labelled with YOLOE and reviewed by the owner, plus a blink check (brightness toggling over 1 to 2 s)
   so steady red lights don't alarm. The Roboflow key is set as the `ROBOFLOW_API_KEY` user environment variable.
   Read it from the environment; never print it or write it into a file.
2. **Sparks and water** (secondary). Public sets are tiny, so build them the same auto-label-and-review way,
   after beacons work.
3. **Test footage**: download a shortlist (public-domain Coast Guard and Navy clips first, then Maersk Iowa and the
   narrowboat CCTV clip), run `vision scan`, and report time to first detection and false alarms.
4. **Gloria dataset import**: planned in `digital-twin/docs/gloria-data-import-plan.md`, **not built**. It loads
   ARC Gloria (about 90.6 million readings from a real ship, Zenodo 18330661, CC BY 4.0) into a raw `gloria.*`
   archive plus the `reading` table, with history and live replay modes and REAL/SIM tags in the dashboard.
   Two owner decisions are still open: whether the starboard main stays simulated, and VPS or Render.
   The 92 MB zip is not in the repo.
5. **PR for video-anomaly into develop**: not opened. Only open it when the owner asks.
6. **Postgres-backed tests for vision**: written, never run on the owner's machine.

## 7. Rules from the owner

- **Ask before pushing, opening a PR, installing large packages (GPU PyTorch, datasets) or starting long training runs.**
  The owner has said "do not push" and "stop training" before, so confirm first.
- Never touch `master`. Branch from `develop`.
- Never commit model weights, datasets, videos over a few MB that aren't already tracked, or API keys.
  `.gitignore` already excludes `models/*.pt` and `training/datasets/`.
- **Don't use the project's old working name anywhere**, in files, commit messages, PR text or history.
  The project is "The Yacht Project", the vessel is "Eris" (or "M/Y Eris"). Check with a case-insensitive
  grep over files and `git log` before any push.
- Present it as a project, not a product: no pricing, pilot sign-ups or marketing copy.
- Keep the 3D twin, engines and tanks unchanged unless asked. The camera watch was added around the Bridge, not into it.
- For UI work, show a mockup and get approval before building.
- Credit datasets in `training/SOURCES.md` and check each licence before use. Real crew response times from the
  Eisenhower incident should only come from the official investigation report; until then they stay blank.
- Stock Ultralytics YOLO is AGPL. Fine for this project; flag it if anything moves toward commercial use.

## 8. Good first steps for a new agent

1. `git fetch` and check out `video-anomaly` (or `develop`), then read `digital-twin/docs/camera-watch.md`.
2. Run the web app in demo mode and press **Play incident** to see the current behaviour.
3. Pick up the next item in section 6 that the owner has asked for, and confirm before anything listed in section 7.
