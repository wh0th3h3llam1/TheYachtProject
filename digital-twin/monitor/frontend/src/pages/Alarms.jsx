import { useEffect, useMemo, useState } from "react";
import { useConsole } from "../lib/console-context.js";
import { api, assetUrl } from "../lib/api.js";
import { useNow } from "../lib/usePoll.js";
import { DETECTORS, SEVERITY, VERDICT, anomalyLabel, formatAge, formatStamp, inferZone, pct, providerLabel, sortAlarms, splitActions, zoneLabel } from "../lib/alarm.js";
import { PriorityTag, StateWord } from "../components/Priority.jsx";
import { Empty, Notice, PanelHead } from "../components/Common.jsx";

function Detail({ alert, onAction, busy }) {
  if (!alert) return <Empty title="No alarm selected">Select a row in the registry to inspect evidence and the AI verdict.</Empty>;
  const verdict = alert.llm_verdict && VERDICT[alert.llm_verdict];
  const prov = providerLabel(alert.llm_provider, alert.llm_model);
  const pending = alert.llm_status === "pending";
  const actions = splitActions(alert.recommended_action);
  const img = assetUrl(alert.evidence_url);

  return (
    <article className="detail" aria-live="polite">
      <header className="detail-head">
        <PriorityTag severity={alert.severity} />
        <StateWord status={alert.status} />
        <span className="num dim">#{alert.id}</span>
      </header>
      <h3 className="detail-title">
        {anomalyLabel(alert.anomaly_type)}
        {alert.source === "simulation" && <span className="drill-tag">Drill</span>}
      </h3>
      <p className="micro">
        {alert.camera_id || "—"} · {zoneLabel(inferZone(alert))} · confidence <span className="num">{pct(alert.confidence)}</span>
        {alert.start_s != null && (
          <> · <span className="num">{Number(alert.start_s).toFixed(1)}–{Number(alert.end_s ?? alert.start_s).toFixed(1)} s</span></>
        )}
      </p>

      <div className="evidence">
        {img ? <img src={img} alt={`Evidence frame for alarm ${alert.id}`} onError={(e) => (e.currentTarget.style.display = "none")} /> : <span className="micro">No evidence frame recorded</span>}
      </div>

      <section className="ai-block">
        <div className="ai-row">
          <p className="eyebrow">AI analyst</p>
          {pending ? (
            <span className="ai-chip pending">AI analyst reviewing…</span>
          ) : verdict ? (
            <span className={`verdict v-${verdict.key}`}>{verdict.word}</span>
          ) : (
            <span className="verdict v-none">{alert.llm_status === "error" ? "Review failed" : "No verdict"}</span>
          )}
        </div>
        <p className="micro num">
          {alert.llm_provider ? `${prov.name} · ${prov.model}` : "—"}
          {alert.llm_latency_ms != null ? ` · ${(Number(alert.llm_latency_ms) / 1000).toFixed(2)} s` : ""}
          {alert.llm_status ? ` · ${alert.llm_status}` : ""}
        </p>
        <p className={`explanation${pending ? " is-pending" : ""}`}>{alert.explanation || "No explanation."}</p>
        {actions.length > 0 && (
          <>
            <p className="eyebrow">Recommended actions</p>
            <ol className="actions">
              {actions.map((a, i) => (
                <li key={i}>{a}</li>
              ))}
            </ol>
          </>
        )}
      </section>

      <dl className="kv compact">
        <div className="kv-row">
          <dt>Raised</dt>
          <dd className="num">{formatStamp(alert.created_at)}</dd>
        </div>
        <div className="kv-row">
          <dt>Updated</dt>
          <dd className="num">{formatStamp(alert.updated_at)}</dd>
        </div>
        <div className="kv-row">
          <dt>Source</dt>
          <dd>{alert.source || "—"}{alert.video_filename ? ` · ${alert.video_filename}` : ""}</dd>
        </div>
      </dl>

      <div className="detail-actions">
        <button type="button" className="btn ack" disabled={alert.status !== "active" || !!busy} onClick={() => onAction("acknowledge", alert.id)}>
          {busy === "acknowledge" ? "Acknowledging…" : "Acknowledge"}
        </button>
        <button type="button" className="btn" disabled={alert.status === "resolved" || !!busy} onClick={() => onAction("resolve", alert.id)}>
          {busy === "resolve" ? "Resolving…" : "Resolve"}
        </button>
      </div>
    </article>
  );
}

export default function Alarms() {
  const { alerts, refreshAlerts } = useConsole();
  const now = useNow(5000);
  const [status, setStatus] = useState("");
  const [severity, setSeverity] = useState("");
  const [type, setType] = useState("");
  const [selectedId, setSelectedId] = useState(null);
  const [fetched, setFetched] = useState(null);
  const [busy, setBusy] = useState(null);
  const [notice, setNotice] = useState(null);

  const all = Array.isArray(alerts.data) ? alerts.data : [];
  const rows = useMemo(
    () => sortAlarms(all.filter((a) => (!status || a.status === status) && (!severity || a.severity === severity) && (!type || a.anomaly_type === type))),
    [all, status, severity, type]
  );
  const types = useMemo(() => Array.from(new Set([...DETECTORS, ...all.map((a) => a.anomaly_type).filter(Boolean)])), [all]);

  const fromList = all.find((a) => a.id === selectedId);
  useEffect(() => {
    if (selectedId == null || fromList) return undefined;
    let alive = true;
    api.alert(selectedId).then((r) => alive && r.ok && setFetched(r.data));
    return () => {
      alive = false;
    };
  }, [selectedId, fromList]);
  const selected = fromList || (fetched && fetched.id === selectedId ? fetched : null);

  async function onAction(kind, id) {
    setBusy(kind);
    const res = kind === "acknowledge" ? await api.acknowledge(id) : await api.resolve(id);
    setBusy(null);
    if (res.ok) {
      setFetched(res.data);
      setNotice(null);
    } else setNotice({ tone: "error", text: `${kind === "acknowledge" ? "Acknowledge" : "Resolve"} failed: ${res.error}` });
    refreshAlerts();
  }

  return (
    <div className="alarms-page">
      <section className="panel">
        <PanelHead label="Registry" title={`Alarms (${rows.length}${rows.length !== all.length ? ` of ${all.length}` : ""})`}>
          <div className="filters">
            <label className="field-inline">
              <span className="field-k">Status</span>
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                <option value="">All</option>
                <option value="active">Unacknowledged</option>
                <option value="acknowledged">Acknowledged</option>
                <option value="resolved">Resolved</option>
              </select>
            </label>
            <label className="field-inline">
              <span className="field-k">Priority</span>
              <select value={severity} onChange={(e) => setSeverity(e.target.value)}>
                <option value="">All</option>
                {Object.entries(SEVERITY).map(([k, v]) => (
                  <option key={k} value={k}>{v.word} ({k})</option>
                ))}
              </select>
            </label>
            <label className="field-inline">
              <span className="field-k">Type</span>
              <select value={type} onChange={(e) => setType(e.target.value)}>
                <option value="">All</option>
                {types.map((t) => (
                  <option key={t} value={t}>{anomalyLabel(t)}</option>
                ))}
              </select>
            </label>
          </div>
        </PanelHead>
        {!rows.length ? (
          <Empty title={alerts.ok === false && !alerts.data ? "Alarm registry offline" : "No alarms match"}>
            {alerts.ok === false && !alerts.data ? "Waiting for GET /alerts." : "Change the filters to widen the search."}
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table alarm-table">
              <thead>
                <tr>
                  <th scope="col">Priority</th>
                  <th scope="col">Anomaly</th>
                  <th scope="col">Camera · zone</th>
                  <th scope="col">Conf.</th>
                  <th scope="col">AI</th>
                  <th scope="col">State</th>
                  <th scope="col">Age</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((a) => (
                  <tr key={a.id} className={`st-${a.status}${selectedId === a.id ? " is-selected" : ""}`} onClick={() => setSelectedId(a.id)}>
                    <td><PriorityTag severity={a.severity} compact /></td>
                    <td>
                      <button type="button" className="link-btn" onClick={(e) => { e.stopPropagation(); setSelectedId(a.id); }} aria-pressed={selectedId === a.id}>
                        {anomalyLabel(a.anomaly_type)}
                      </button>
                      {a.source === "simulation" && <span className="drill-tag">Drill</span>}
                    </td>
                    <td className="dim">{a.camera_id || "—"} · {zoneLabel(inferZone(a))}</td>
                    <td className="num">{pct(a.confidence)}</td>
                    <td>{a.llm_status === "pending" ? <span className="ai-chip pending">reviewing…</span> : a.llm_verdict && VERDICT[a.llm_verdict] ? <span className={`ai-chip v-${VERDICT[a.llm_verdict].key}`}>{VERDICT[a.llm_verdict].word}</span> : <span className="dim">—</span>}</td>
                    <td><StateWord status={a.status} /></td>
                    <td className="num dim">{formatAge(a.created_at, now)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel detail-panel" aria-label="Alarm detail">
        <PanelHead label="Detail" title="Alarm record" />
        <Notice notice={notice} onClose={() => setNotice(null)} />
        <Detail alert={selected} onAction={onAction} busy={busy} />
      </section>
    </div>
  );
}
