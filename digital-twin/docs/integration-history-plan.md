# Integration and contribution history for review

The proposed history covers August 25 through December 6, 2026, in Pacific time. The review branch starts at `video-anomaly` commit `5a93347`. The four August prototype commits, the November platform merge and all three video commits are already ancestors of that tip. The owner approved committing the integration on this branch. Historical reconstruction still requires the source evidence described below.

## People and evidence

| Member | Confirmed starting point | Assigned review area |
| --- | --- | --- |
| Ash / Aarsh, August identity `wh0th3h3llam1` | `d744d38` added React, the dashboard API client and dashboard components. Later Eris changes use the existing `wh0am1` identity. | Dashboard behavior, API client, Eris platform, service integration and Bridge data wiring. |
| Kenil, August identity `kenilhimmatbhaivaghasiya` | `a39e430` added FastAPI detection routes and prototype processing. | Detection API, pixel-based perception, ML training and evaluation, ONNX runtime, camera health and model provenance. |
| Yug, August identity `Yugp72` | `3edb629` added database setup, models and schemas. | Database schemas, migrations, saved alerts, evidence metadata, history, retention and data integrity. |
| Deven, August identity `Deven-0012` | `94d4749` added dashboard styling. | Frontend presentation, responsive layouts, camera tiles, alarm states and the operator console. Ash owns the dashboard's data wiring. |

The August record agrees with the Git objects. Workbooks 1 and 2 and Aarsh's vision design spec establish the earlier assignments. The two submitted fall logbooks establish meeting milestones. The report appendix says the fall roles were not originally mapped to names. The table uses the owner's current assignments for reviewing unattributed work. These assignments do not establish who authored an older patch. The snapshot's 48-commit proposal sometimes conflicts with Git and extends past December 6.

## Proposed sequence

Dates in the following table are search windows for original patches, submitted versions, handoffs and run manifests. Preserve one coherent change per recovered commit. A blank period is acceptable.

| Window | Ash | Kenil | Yug | Deven |
| --- | --- | --- | --- | --- |
| Aug 25–Sep 7 | Preserve dashboard/API client `d744d38`. | Preserve detection API `a39e430`. Look for the first recorded-video detector after the Sep 7 design decision. | Preserve DB/schema `3edb629`. | Preserve stylesheet `94d4749`. |
| Sep 8–21 | Look for dashboard wiring for alert reads and acknowledge/resolve. | Detector thresholds, temporal confirmation and first smoke/fire examples. | Evidence of alert inserts and persistence before explanation. | Alert cards, severity styles and acknowledgement states. |
| Sep 22–Oct 5 | Trace the end-to-end prototype demo and the API client used for the Sep 30 review. | Detector comparison, synthetic evaluation inputs and dated results. | Event query and API payload fixtures used in the review. | Dashboard layout, event timeline and dated presentation captures. |
| Oct 6–19 | Trace design and API changes after the advisor review. | Identify any independently dated inference-service or model-export work. | Identify schema designs for sources, evidence and event identity. | Locate versioned layouts for evidence and operator review. |
| Oct 20–Nov 2 | Dashboard-to-evidence interface and telemetry integration proposals. | Camera observations, model confidence and witness inputs. | Event/evidence relationships, storage and migrations. | Proposed evidence, approval and decision states. The Oct 20 log records several as design work. |
| Nov 3–16 | Trace the stable API/dashboard demo described Nov 3. | Separate runnable recorded-video detection from experimental perception. | Recover SQLite/SQLAlchemy alert lifecycle and restart checks. | Verify acknowledge/resolve styling against the demonstrated screens. |
| Nov 17–30 | Preserve `1c0eb85`, PR merge `8bc8168` and camera-watch commit `e49891c`. The Nov 17 twin walkthrough is independent evidence of scope. | Review separately attributable camera integration or benchmark patches. | Review stored camera events and schema contributions against original patches. | Review Bridge/Cameras shell styling and alarm visuals against dated versions. |
| Dec 1–6 | Preserve Eris training commits `be97f18` and `5a93347` under their recorded author. | Reconstruct separate monitoring-model runs only with the source, run manifest and confirmed identity. | Reconcile dated evidence-storage, migration and validation changes. | Reconcile dated operator-console styling, layout and incident presentation changes. |

The snapshot handoff groups several approval, migration, sync and quantization changes under the night of Dec 6–7. A separate timestamped artifact is necessary to place one of those changes by the Dec 6 Pacific cutoff. Later functional changes still belong in the working project and carry their real integration date.

## Candidate patches for the four reviewers

| Reviewer | Example subject if the original work is recovered | Files and proof to examine |
| --- | --- | --- |
| Ash | `feat(dashboard): read camera and alarm state from the API` | Original React client and matching API responses. The new combined-mode route wiring is current integration work. |
| Kenil | `feat(perception): run the fire and smoke detector on recorded video` | Original detector and FastAPI changes, training script revision, run manifest, model hash and held-out result. Distinguish the monitor's ONNX runs from Eris's existing training commits. |
| Yug | `feat(storage): persist alert status and incident evidence` | Original SQLAlchemy schema, migration, evidence metadata and acknowledge/resolve tests. Use the first source version that actually contains each change. |
| Deven | `feat(console): style camera tiles and alarm states` | Operator-console HTML/CSS or dashboard component diff with a corresponding dated version or submission. Keep API reads and writes with their actual author. |

The record already supplies the four Aug 25 author times in order: Yug 3:08 PM, Kenil 5:42 PM, Ash 6:55 PM and Deven 10:41 PM PDT. Use each recovered patch's original timezone. When a source gives only a day or a sprint, preserve that precision in the message and use the actual import timestamp unless more precise metadata is confirmed.

## Approval and Git procedure

1. For each potential patch record the original source, file list, diff, contributor, supported author date, timezone and verification. A person can confirm their contribution; assigning a role today does not supply a historical date. Check a snapshot diff against both the inherited tree and adjacent recovered snapshots.
2. Keep existing Git objects. Prefer original commits, bundles or dated patches. For a verified historical change, preserve the original author identity and supported author date, with the actual import time as committer date. For a sprint-only change, use its actual commit date and put the sprint and evidence in the message. Confirm any co-authorship with the relevant members.
3. If early source is recovered, construct that historical sequence from the last August prototype hash `94d4749` on a temporary branch. Reconcile the verified changes with the working integration branch. Inspect differences per file to avoid reintroducing old prototypes or losing later fixes. The team snapshot is a file import and has no Git parent.
4. Review proposed commit boundaries by behavior: persistence and migrations; detection and model configuration; console presentation; Eris API and dashboard integration; final cross-system verification. Split mixed files by hunk where appropriate. Keep evidence-gated safety code under its verified contributor. Any new integration or adapted code receives its actual integration date and authorship.
5. Present the proposed commits, exact authors, dates, dependencies and test evidence to the owner. Commit only after approval. Publishing or opening a PR requires its own authorization. The protected master and existing video branch retain their original history.
