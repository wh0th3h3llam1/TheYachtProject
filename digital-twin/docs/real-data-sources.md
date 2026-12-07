# Real data for testing the Eris twin

The boat is not instrumented yet. These public datasets give real readings to replay through
the twin's ingest API (`POST /api/ingest/signalk` or `eris backfill`) until it is.

| Dataset | Recorded on | What it has | Rate | Licence |
| --- | --- | --- | --- | --- |
| [ARC Gloria main machinery](https://zenodo.org/records/18330661) | Real ship, Colombian Navy, Sep–Dec 2025 | Pressures and temperatures, port and starboard mains and generator engines (full list in its Data Dictionary.xlsx) | 1 Hz | CC BY 4.0 |
| [Marine Engine Fault dataset](https://research.aalto.fi/en/datasets/marine-engine-fault-experimental-dataset/) ([paper](https://arxiv.org/pdf/2607.19444)) | Test bench, 3-cylinder marine diesel, 420 rpm | ~70 channels: rpm, exhaust per cylinder and turbo, coolant, lube oil, charge air, fuel temps, fuel flow, cooling-water flows. 1 normal run + 15 labelled fault runs | 1–2 s | CC BY 4.0 |
| [FuelCast](https://arxiv.org/abs/2510.08217v1) | Three real ships, 3–12 months | Fuel consumption (flow meter), speed over ground, position, heading, weather | 5 min | See dataset |
| Signal K / canboat sample logs | Various | Format samples; contents not yet checked | — | Apache-2.0 / per repo |

## Plan

1. **Gloria first.** Map its columns to our Signal K paths, replay at real time or faster. The dashboard then shows real engine behaviour.
2. **Fault dataset.** Scale values to the VT900M ranges and replay the fault runs to measure whether the rules and anomaly detector catch each fault, and how early.
3. **FuelCast.** Check the derived fuel burn, range and nm/gal against real ships.

None of these covers batteries, tanks or genset AC readings, so those stay simulated and are labelled as such.
Each importer is about half a day of work. Credit each dataset where it is used (CC BY 4.0).
