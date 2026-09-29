import { useState } from "react";
import { Link } from "react-router-dom";
import { api, assetUrl } from "../lib/api.js";
import { usePoll } from "../lib/usePoll.js";
import { useConsole } from "../lib/console-context.js";
import { anomalyLabel, pct, sevInfo, zoneLabel, zoneFromText } from "../lib/alarm.js";
import ScoreTimeline from "../components/ScoreTimeline.jsx";
import { Empty, Notice, PanelHead } from "../components/Common.jsx";

const DRILLS = [
  { type: "smoke", confidence: 0.86, camera: "engine_room_cam_1" },
  { type: "leak", confidence: 0.72, camera: "bilge_cam_1" },
  { type: "overheating", confidence: 0.91, camera: "engine_room_thermal_1" },
  { type: "abnormal_motion", confidence: 0.67, camera: "aft_deck_cam_1" },
  { type: "fire", confidence: 0.88, camera: "engine_room_cam_1" },
  { type: "person", confidence: 0.75, camera: "aft_deck_cam_1" }
];

const fmt = (v, d = 1) => (v == null || Number.isNaN(Number(v)) ? "—" : Number(v).toFixed(d));

function Stat({ k, v, u }) {
  return (
    <div className="stat">
      <span className="stat-k">{k}</span>
      <span className="stat-v num">
        {v}
        {u && <span className="stat-u">{u}</span>}
      </span>
    </div>
  );
}

export default function Forensics() {
  const { refreshAlerts, online } = useConsole();
  const [videos] = usePoll(api.videos, 0);
  const [busy, setBusy] = useState(null);
  const [file, setFile] = useState(null);
  const [result, setResult] = useState(null);
  const [notice, setNotice] = useState(null);
  const [drillNotice, setDrillNotice] = useState(null);
  const [drillBusy, setDrillBusy] = useState(null);

  const list = Array.isArray(videos.data) ? videos.data : [];

  async function run(label, fn) {
    setBusy(label);
    setNotice({ tone: "info", text: `Analyzing ${label}… this can take a while for long clips.` });
    const res = await fn();
    setBusy(null);
    if (res.ok) {
      setResult(res.data);
      const n = (res.data && res.data.alerts_created) || 0;
      setNotice({ tone: "ok", text: `Analysis complete · ${n} alarm${n === 1 ? "" : "s"} raised.` });
      refreshAlerts();
    } else {
      setNotice({ tone: "error", text: `Analysis failed: ${res.error}` });
    }
  }

  async function drill(d) {
    setDrillBusy(d.type);
    const res = await api.simulate({ camera_id: d.camera, anomaly_type: d.type, confidence: d.confidence });
    setDrillBusy(null);
    if (res.ok && res.data) {
      setDrillNotice({ tone: "ok", text: `Drill alarm #${res.data.id} raised · ${sevInfo(res.data.severity).word} · ${anomalyLabel(res.data.anomaly_type)}` });
      refreshAlerts();
    } else {
      setDrillNotice({ tone: "error", text: `Drill failed: ${res.error}` });
    }
  }

  const events = (result && Array.isArray(result.events) && result.events) || [];

  return (
    <div className="forensics">
      <div className="forensics-side">
        <section className="panel">
          <PanelHead label="Evidence source" title="Sample library" />
          {!list.length ? (
            <Empty title={videos.ok === false ? "Backend offline" : "No samples on server"}>Samples are listed from GET /videos.</Empty>
          ) : (
            <ul className="sample-list">
              {list.map((v) => (
                <li key={v.filename} className="sample">
                  <div>
                    <span className="sample-name">{v.filename}</span>
                    <span className="micro num">
                      {v.kind === "thermal" ? "THERMAL" : "RGB"} · {zoneLabel(v.zone || zoneFromText(v.filename))} · {fmt(v.duration_s)} s
                    </span>
                  </div>
                  <button type="button" className="btn" disabled={!!busy} onClick={() => run(v.filename, () => api.analyzeSample(v.filename))}>
                    {busy === v.filename ? "Analyzing…" : "Analyze"}
                  </button>
                </li>
              ))}
            </ul>
          )}

          <form
            className="upload"
            onSubmit={(e) => {
              e.preventDefault();
              if (file) run(file.name, () => api.processVideo(file));
            }}
          >
            <label className="field">
              <span className="field-k">Upload a clip</span>
              <input type="file" accept="video/*" onChange={(e) => setFile(e.target.files && e.target.files[0] ? e.target.files[0] : null)} />
            </label>
            <button type="submit" className="btn primary" disabled={!file || !!busy}>
              {busy && file && busy === file.name ? "Analyzing…" : "Upload & analyze"}
            </button>
          </form>
        </section>

        <section className="panel drill-panel">
          <PanelHead label="Training" title="Drill" />
          <p className="micro">Raises a simulated alarm through POST /simulate-detection. Drill alarms are tagged in every list.</p>
          <div className="drill-grid">
            {DRILLS.map((d) => (
              <button key={d.type} type="button" className="btn drill-btn" disabled={!!drillBusy || online === false} onClick={() => drill(d)}>
                <span className="drill-k">Drill</span>
                <span>{anomalyLabel(d.type)}</span>
                <span className="num dim">{d.confidence.toFixed(2)}</span>
              </button>
            ))}
          </div>
          <Notice notice={drillNotice} onClose={() => setDrillNotice(null)} />
        </section>
      </div>

      <section className="panel forensics-main" aria-busy={!!busy}>
        <PanelHead label="Post-incident review" title={result ? result.video_filename || "Analysis" : "Forensic analysis"} />
        <Notice notice={notice} onClose={busy ? undefined : () => setNotice(null)} />
        {!result ? (
          <Empty title="No analysis loaded">Pick a sample or upload a clip. The detector-score timeline, events and evidence frames appear here.</Empty>
        ) : (
          <>
            <div className="stat-row">
              <Stat k="Frames" v={result.frames_processed ?? "—"} />
              <Stat k="Analysis" v={fmt(result.analysis_fps)} u="fps" />
              <Stat k="Processing" v={fmt(result.processing_ms, 0)} u="ms" />
              <Stat k="Duration" v={fmt(result.duration_s)} u="s" />
              <Stat k="Source" v={result.width && result.height ? `${result.width}×${result.height}` : "—"} />
              <Stat k="Alarms raised" v={result.alerts_created ?? 0} />
            </div>

            {Array.isArray(result.timeline) && result.timeline.length ? (
              <ScoreTimeline timeline={result.timeline} events={events} duration={result.duration_s} />
            ) : (
              <Empty title="No timeline returned" />
            )}

            <h3 className="sub-title">Detected events ({events.length})</h3>
            {!events.length ? (
              <Empty title="No events detected">Every detector stayed below its threshold for this clip.</Empty>
            ) : (
              <ul className="event-list">
                {events.map((e, i) => (
                  <li key={i} className={`event c-${e.event_type}`}>
                    <div className="event-thumb">
                      {e.evidence_url ? (
                        <img src={assetUrl(e.evidence_url)} alt={`Evidence frame for ${anomalyLabel(e.event_type)} at ${fmt(e.start_s)} s`} loading="lazy" onError={(ev) => (ev.currentTarget.style.visibility = "hidden")} />
                      ) : (
                        <span className="micro">No frame</span>
                      )}
                    </div>
                    <div className="event-body">
                      <span className="event-type">
                        <span className="swatch" aria-hidden="true" />
                        {anomalyLabel(e.event_type)}
                      </span>
                      <span className="num">
                        {fmt(e.start_s)}–{fmt(e.end_s)} s · frames {e.start_frame ?? "—"}–{e.end_frame ?? "—"}
                      </span>
                      <span className="num dim">confidence {pct(e.confidence)} · peak frame {e.peak_frame ?? "—"}</span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {Array.isArray(result.alert_ids) && result.alert_ids.length > 0 && (
              <p className="micro">
                Alarm ids: <span className="num">{result.alert_ids.join(", ")}</span> · <Link to="/alarms">review in Alarms →</Link>
              </p>
            )}
          </>
        )}
      </section>
    </div>
  );
}
