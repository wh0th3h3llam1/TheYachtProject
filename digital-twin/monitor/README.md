# Run the integrated project

Run these commands from the root of this worktree in PowerShell. The local review environment already has the dashboard build, Python environment, two active ONNX models and the demonstration recordings.

```powershell
.\digital-twin\monitor\backend\.venv\Scripts\python.exe -m eris_monitor.cli serve --project
```

Open [the project](http://127.0.0.1:8600/). The homepage links to the [camera watch](http://127.0.0.1:8600/app/), [Bridge](http://127.0.0.1:8600/twin/) and [control room](http://127.0.0.1:8600/control-room/). The [operator console](http://127.0.0.1:8600/console) shows the alarm history. Stop the server with Ctrl+C.

## Try a recording

1. In the control room, sign in with a demonstration operator from `config/vessel.yaml`. Choose the demo for the recorded President Eisenhower main engine-room fire. The forward camera switches to the recording. The active fire/smoke model processes the video pixels locally.
2. Open the camera watch in a second tab. Its event log shows the incident from the control room. The same alert ID is used as its status changes. The original **Play incident** button still runs the inherited video-track replay.
3. Acknowledge the incident in the control room. Open the saved snapshot or clip. In the operator console, resolve the alarm with the applicable disposition. Reload the camera watch to see the saved state. Start-of-demo reset closes open demonstration alarms. Resolved records and evidence stay available across restarts.
4. The project runs with a local SQLite database and saved evidence under the ignored `monitor/var/` folder. Actions are simulated. All video inputs supplied here are recordings or illustrations. Online AI and shore sync are optional. Set `YW_LLM_ENABLED=0` to keep the local analyst in template mode during a demo.

## Full Eris data platform

For live database-backed Bridge readings, Signal K, the Eris alarm API and database Q&A, set `DATABASE_URL` to the intended Eris PostgreSQL database, optionally set `SIMULATE=1`, and add `--with-twin-api` to the command above. The server runs the existing Eris startup migrations. It mounts that API at `/eris/api/` and connects the Bridge and camera watch to it. The operator console keeps the monitor's authenticated API and SQLite store. The camera watch reads operator alerts by ID, so viewing an alert never writes another copy. Eris playback events and the monitor's independently detected incidents retain their sources. A separately running Eris service and the original Docker setup still use the original routes.

## Prepare another checkout

Use Python 3.12, Node 22 or newer and the local source snapshot supplied by a team member. No model training is required.

```powershell
py -3.12 -m venv digital-twin/monitor/backend/.venv
$python = (Resolve-Path digital-twin/monitor/backend/.venv/Scripts/python.exe).Path
& $python -m pip install -e ./digital-twin/monitor/backend -e "./digital-twin/backend[test]" pytest
npm.cmd --prefix digital-twin/web ci
npm.cmd --prefix digital-twin/web run build
& $python digital-twin/monitor/prepare_assets.py 'D:\Code\yachtwatch'
& $python -m eris_monitor.cli serve --project
```

`prepare_assets.py` verifies the SHA-256 hashes in [the asset manifest](local-assets.json) before installing the active fire/smoke and person models and nine local media files. Weights and research-only media are ignored by Git. Three small public-domain Navy clips have their [credits](data/cctv/README.md) in the recording catalogue. The original camera watch has separate trained weights and versioned tracks. Keep both pipelines' evaluation footage out of the training sets.

For an offline test run, set `YW_LLM_ENABLED=0` and run `python -m pytest digital-twin/monitor/backend/tests` from the repository root using this environment. The Eris backend suite uses `TEST_DATABASE_URL` and **drops the public schema**. Give it a dedicated disposable database. Training and benchmark source is under `ml/`. New video benchmark outputs go to ignored `ml/evaluation/local-results/`. Historical results describe the source team's corpus, which is larger than the locally supplied clips.

## What was verified locally

The dashboard production build passed. The inherited Eris backend passed 18 tests against disposable PostgreSQL 17. The monitoring suite passed 158 tests against disposable SQLite. In Chromium, the full-stack server exposed 148 registered Eris paths and four cameras. The recorded engine-room fire produced an alert in the control room and the inherited camera-watch log. The same ID and downloadable evidence clip survived acknowledgement, resolution, page reload and a server restart.

Five local CCTV recordings were opened with the benchmark as a smoke test; no new accuracy estimate or training run was produced. TimescaleDB, hosted deployments, external AI and real-vessel hardware were outside this local verification.
