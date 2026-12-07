# Eris twin backend

The data platform behind the dashboard in `twin/`. It takes Signal K data from the boat, checks it against the
point schema, stores it in PostgreSQL (TimescaleDB if available), works out derived values, runs alarm rules and
anomaly detection, and serves everything to the dashboard over REST and WebSocket. Claude sits on top and answers
questions from the database, explains alarms and writes watch reports.

```
Signal K server aboard ──ws──┐
CSV backfill ────────────────┼─► parse + validate ─► store raw ─► derive ─► rules ─► anomalies ─► live hub ─► dashboard
POST /api/ingest/signalk ────┘        │ unknown paths       │ reading, latest            │ events          ▲
Built-in simulator ──────────┘        ▼                     ▼                            ▼                 │
                                  quarantine          PostgreSQL / TimescaleDB ◄── Claude tools (read-only)┘
```

## Run it

With Docker (TimescaleDB, the API and the simulator):

```bash
docker compose up --build
open http://localhost:8000/twin/      # the dashboard switches to "Live · twin API"
```

Without Docker, against any PostgreSQL 14+:

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
export DATABASE_URL=postgresql://eris:eris@localhost:5432/eris
SIMULATE=1 uvicorn eris.api:app --port 8000     # migrations run on startup
```

A dashboard hosted elsewhere can point at the API with `twin/?api=https://your-api.example.com`.

## Getting real data in

| Source | How |
| --- | --- |
| Signal K server aboard | `SIGNALK_URL=ws://boat.local:3000/signalk/v1/stream?subscribe=all`. Reconnects with backoff. |
| Anything that can POST | `POST /api/ingest/signalk` with a Signal K delta (or a list of up to 500), header `X-Ingest-Token`. |
| Streaming | `WS /api/ingest/ws?token=…`, one delta per message. |
| History | `eris backfill data.csv` with columns `time,path,value` in SI units. Runs the full pipeline, alarms included. |
| Test traffic | `SIMULATE=1` in-process, or `eris simulate --scenario fault --url …/api/ingest/signalk`. |

Paths come from `schema/points.yaml` in ahb-sjsu/eris (vendored in `eris/vendor/`). Values are SI on the wire
(K, Pa, m/s, ratio 0–1) and converted to °F, psi, kn and % only for display. A reading on a path that is not in
the schema goes to the `quarantine` table instead of being dropped silently.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql://eris:eris@localhost:5432/eris` | PostgreSQL connection |
| `SIGNALK_URL` | unset | Follow a Signal K server |
| `INGEST_TOKEN` | unset | Required token for the ingest endpoints when set |
| `SIMULATE`, `SIM_SCENARIO` | off, `cruise` | Built-in simulator: `anchor`, `cruise`, `full`, `fault` |
| `ANTHROPIC_API_KEY` | unset | Turns the AI on. Without it everything else still works. |
| `ERIS_AI`, `ERIS_AI_MODEL` | on, `claude-opus-5-5` | Switch AI off, or choose the model |
| `REPORT_EVERY_H` | 0 | Write a watch report every N hours |
| `LIVE_INTERVAL_S` | 1 | How often the dashboard gets a snapshot |
| `CORS_ORIGINS` | `*` | Origins allowed to call the API |

## API

| Method | Path | Returns |
| --- | --- | --- |
| GET | `/api/health` | Database, AI and pipeline status, row counts |
| GET | `/api/points?prefix=` | The point registry |
| GET | `/api/live?prefix=` | Latest value of every path, display units |
| GET | `/api/history?paths=a,b&hours=1&bucket_s=` | Bucketed avg/min/max per path (≤ 2,000 points per series) |
| GET | `/api/stats?path=&hours=24` | Mean, min, max, median, stddev |
| GET | `/api/events?open=&hours=&severity=` | Alarms and advisories |
| POST | `/api/events/{id}/ack`, `/api/events/{id}/explain` | Acknowledge, or ask Claude to explain |
| GET | `/api/quarantine` | Rejected paths and why |
| WS | `/api/live/ws` | Snapshot, then `snapshot`, `event`, `event.cleared`, `event.explained` messages |
| POST | `/api/ask` | `{question, history}` → Claude's answer plus the queries it ran |
| POST | `/api/reports/watch?hours=24` | Watch report, saved as an insight |
| GET | `/api/insights?kind=` | Saved answers and reports |
| POST | `/api/sim/scenario` | Switch the simulator scenario |

## Layout

| File | Job |
| --- | --- |
| `eris/registry.py` | Flattens points.yaml into paths, adds Signal K navigation and twin-derived paths |
| `eris/signalk.py` | Parses deltas, applies aliases, rejects unknown or non-numeric values |
| `eris/transform.py` | Froude number, fuel burn, endurance, range, tank volumes, genset kVA |
| `eris/rules.py` | Threshold rules; battery rules are the professor's `bms.py` unchanged |
| `eris/anomaly.py` | Per-path, per-RPM-band baselines (Welford); flags |z| > 4 held for 5 samples |
| `eris/pipeline.py` | Wires the steps above together and debounces events |
| `eris/store.py` | All SQL |
| `eris/ai/` | Claude: tool definitions and the assistant |
| `eris/migrations/` | Schema; `002_timescale.sql` adds hypertable, compression, 1-minute rollup and 90-day retention |

## Tests

```bash
TEST_DATABASE_URL=postgresql://eris:eris@localhost:5432/eris_test pytest -q
```

The test database is wiped on every run. The AI tests use a fake client and never call the API.

## Credits

`eris/vendor/points.yaml` is from [ahb-sjsu/eris](https://github.com/ahb-sjsu/eris), CC BY 4.0.
`eris/vendor/bms.py` is from the same repository, MIT licence. Both are unchanged.
