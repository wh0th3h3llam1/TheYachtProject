# Gloria Data Import Plan

Nov 26, 2026 · @Evo · Status: **waiting for your approval**. Nothing has been built yet.

## Summary

Load every value from the ARC Gloria dataset (about 90.6 million readings from a real ship) into the twin's database. Map the readings onto Eris's gauges, and replay them through the full pipeline, so the dashboard, alarms, anomaly detection and Claude all run on real engine data. Ship it as one Docker Compose stack (database, API, dashboard) that runs on your VPS with a single command. You won't need Docker on your own computer.

Two choices are yours before I start; they're in **Decisions for you** at the end.

## What's in the data

The dataset is downloaded and its checksum matches Zenodo's. It is saved in the project files under `datasets/gloria/`: the 92 MB zip, the README and the data dictionary.

| File | Rows | Values | Operating rows | Columns |
| --- | --- | --- | --- | --- |
| `main_engine.csv` | 4,389,876 | 46.9 M | 4,372,476 (rpm ≥ 100) | rpm, oil pressure, oil temp, fresh water temp, seawater outlet temp, 6 cylinder temps, navigation leg |
| `generator_port.csv` | 4,375,719 | 26.2 M | 2,196,632 | oil pressure, fuel pressure, rpm, fresh water temp, oil temp, seawater outlet temp |
| `generator_starboard.csv` | 4,372,583 | 17.5 M | 2,368,508 | oil pressure, fuel pressure, rpm, oil temp |

- **Time span:** 2025-09-08 to 2025-12-19, with data on 80 days. Recorded once per second, in Colombia time (UTC−5). There are gaps when the ship was sailing or in port.
- **Operating ranges seen:** main engine 503–969 rpm, oil 1.7–3.6 bar, cylinder temps up to 600 °C. Gensets run near 1,800 rpm.
- **What's missing:** speed, position, fuel flow, tank levels, batteries and generator AC output. Gloria has **one** main engine; Eris has two.

## How the data maps to Eris

| Gloria column | Eris path | Conversion |
| --- | --- | --- |
| main `engine_rpm` | `propulsion.port.rpm` | none |
| main `oil_pressure_bar` | `propulsion.port.lubeOilPressure` | bar → Pa |
| main `freshwater_temp_c` | `propulsion.port.freshWaterTemp` | °C → K |
| main `seawater_outlet_temp_c` | `propulsion.port.rawWaterExhaustTemp` | °C → K. This is the heat-exchanger outlet, not the exhaust mixer, so the raw-water alarm limit gets retuned |
| main `cyl_1…3_temp_c` | `propulsion.port.egt.left` (mean of 3) | °C → K |
| main `cyl_4…6_temp_c` | `propulsion.port.egt.right` (mean of 3) | °C → K |
| main `oil_temp_c`, each `cyl_N_temp_c` | new paths `propulsion.port.lubeOilTemp`, `propulsion.port.cylinderTemp.1…6` | added to the registry as twin extensions, marked as Gloria-sourced |
| port gen → genset 1, starboard gen → genset 2 | `electrical.generators.{1,2}.rpm`, `.lubeOilPressure`, `.fuelPressure`, `.freshWaterTemp`, `.rawWaterExhaustTemp` | bar → Pa, °C → K |
| gen oil temp | new path `electrical.generators.{1,2}.lubeOilTemp` | °C → K |
| — | `electrical.generators.{1,2}.frequency` | derived: rpm ÷ 30 (1,800 rpm = 60 Hz) |

Everything else stays simulated: starboard main (see decision 1), speed and navigation, tanks, batteries and generator AC. The dashboard will show a **REAL** or **SIM** tag beside every gauge, so nobody mistakes one for the other.

## How everything gets saved

There are two layers, so nothing is lost and the twin still has one clean model.

1. **Raw archive (lossless).** Three tables, `gloria.main_engine`, `gloria.generator_port` and `gloria.generator_starboard`, hold every row and column exactly as published, including NaN gaps and the navigation leg. Timestamps are stored in UTC. This is the source of truth for the dataset and can be re-processed at any time.
2. **Twin readings.** Every mapped value goes into the existing `reading` table with source `gloria`, through the same pipeline as live data: validation, derived values, rules, anomaly baselines and events. That's about 66 million readings after mapping.

A `dataset` table records what was imported: file, checksum, row counts, licence, and the time it was loaded. Re-running the import is safe; it skips files already loaded.

**Size:** about 9–10 GB in plain PostgreSQL, or roughly 1 GB with TimescaleDB compression, which is already in our migrations. This is the main reason I recommend the VPS below.

## Replay: making it look live

- **History mode:** all 80 days are loaded at their real dates. Charts, statistics, the watch report and Claude can look at any day, for example "what did the main engine do on 14 October?"
- **Live replay mode:** `eris replay gloria --leg <name> --speed 1x|10x|60x` streams one navigation leg with timestamps shifted to now. The dashboard then moves exactly as it did on the ship. The dashboard gets a small Replay panel to pick a leg and speed.

## Building the twin on real data

- **Alarm limits:** retune engine limits per engine type. Gloria's sensors hit 600 °C, which is the sensor's maximum, and that trips our 1,100 °F (593 °C) exhaust alarm. That's correct behaviour, and a good test.
- **Anomaly baselines:** learn them from the first 60 days and score the last 20. I'll report how many anomalies were flagged and show the top cases.
- **Claude:** add one fact to its prompt: "port main and gensets are replayed from ARC Gloria; values are real but from another ship".
- **Tests:** add an importer test on a 1,000-row sample of each file. The sample is cut from the real data and committed. Plus a mapping test for every unit conversion.

## Deployment

**Recommended: your VPS with Docker Compose.** I write everything; you run two commands.

- **What runs:** TimescaleDB (PostgreSQL 16), the twin API (which also serves the homepage and dashboard), and Caddy for HTTPS on your domain.
- **Server size:** 2 vCPU, 4 GB RAM, 30 GB disk, Ubuntu 22.04 or 24.04.
- **Setup:** `deploy/install.sh` installs Docker, clones the repo, writes a `.env` with random passwords, starts the stack, and runs the Gloria import once (about 1 hour on that size).
- **Updates:** `git pull && docker compose up -d --build`.
- **Security:** the ingest token is set. Postgres is not exposed to the internet. The API key goes in `.env` only.

**Alternative: Render.** It works for the app, but its managed Postgres has no TimescaleDB as far as I know. So 66 million readings would need a paid database plan with 10+ GB of storage, and charts over months would be slower. Fine for a demo with one replayed leg, not for the full archive.

I can't run Docker in my workspace, so the first real Docker build happens on your VPS. Before that, I'll run the same stack without Docker here, with the full import and tests, so the code is proven first.

## Order of work

1. Raw archive tables and the importer, then load all three files here and check the counts against the table above.
2. Mapping, new registry paths, and replay through the pipeline. History mode first, then live replay.
3. Retune limits, add the anomaly back-test, update Claude's facts, and add tests.
4. Dashboard: REAL/SIM tags, the Replay panel, and the data source in the pipeline panel.
5. Docker Compose with TimescaleDB and Caddy, the install script, and a deploy guide.
6. Push to the same PR, then deploy on your VPS with you.

Rough effort: one to two working sessions.

## Decisions for you

1. **Starboard main engine:** keep it simulated (recommended, honest), or replay a different Gloria leg into it so both mains show real data. The second is real data, but not from the same moment.
2. **Hosting:** your VPS (recommended), or Render.

For the VPS I'll need its OS, and a domain name if you want HTTPS. You'll run the install script yourself, so I don't need your password or SSH key.

## Credit

ARC Gloria dataset, Zenodo record 18330661, CC BY 4.0. The README and the dashboard footer will credit it.
