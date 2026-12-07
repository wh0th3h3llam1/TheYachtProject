# The Yacht Project site

The homepage and Bridge run as a static site. The [integrated control room](monitor/README.md) also serves the existing camera watch, recorded-video detection and saved incidents. See the [four-person history proposal](docs/integration-history-plan.md) for the August–December review.

- `/` — The Yacht Project homepage (Eclipse direction).
- `/twin/` — Eris bridge twin: a digital-twin dashboard for M/Y Eris built on [ahb-sjsu/eris](https://github.com/ahb-sjsu/eris). 3D hull lofted from the repo's deck offsets, engine RPM gauges, tanks, gensets, BMS start banks and trim regime. Values are simulated until the Signal K feed is live.

![Eris twin](docs/twin-cruise.png)

## Deploy

- **Netlify / Vercel**: import this repo, framework "Other", no build command, publish directory `digital-twin`.
- **Render**: New → Blueprint → pick this repo (uses `render.yaml`), or New → Static Site with an empty build command and publish directory `digital-twin`.
- **GitHub Pages**: Settings → Pages → needs the site at the repo root or in `/docs`, so use Netlify, Vercel or Render for this folder.

## Backend and data workflow

The dashboard works on its own with an in-browser simulation. With the backend in [`backend/`](backend/README.md)
it shows real data: Signal K ingest, PostgreSQL/TimescaleDB storage, derived values, alarm rules, anomaly
detection, and Claude answering questions from the database. From this folder, run `docker compose up --build` and open
http://localhost:8000/twin/.
