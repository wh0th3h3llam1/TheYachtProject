import { api } from "../lib/api.js";
import { usePoll } from "../lib/usePoll.js";
import { anomalyLabel } from "../lib/alarm.js";
import { Empty, PanelHead } from "../components/Common.jsx";

const asList = (v) => (Array.isArray(v) ? v : v == null || v === "" ? [] : [v]);
const isScalar = (v) => v == null || ["string", "number", "boolean"].includes(typeof v);
const show = (v) => (v == null ? "—" : typeof v === "boolean" ? (v ? "Yes" : "No") : typeof v === "number" ? (Number.isInteger(v) ? v : v.toFixed(3)) : String(v));

function pickArray(data, key) {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data[key])) return data[key];
  return [];
}

function DatasetCard({ ds }) {
  const name = ds.name || ds.title || ds.id || "Untitled dataset";
  const tags = asList(ds.relevance || ds.relevance_tags || ds.tags || ds.anomaly_types);
  const link = ds.url || ds.link || ds.homepage;
  const commercial = ds.commercial_use ?? ds.commercial;
  return (
    <li className="ds-card">
      <h3 className="ds-name">{name}</h3>
      <dl className="kv compact">
        <div className="kv-row"><dt>Modality</dt><dd>{show(Array.isArray(ds.modality) ? ds.modality.join(", ") : ds.modality)}</dd></div>
        <div className="kv-row"><dt>License</dt><dd>{show(ds.license)}</dd></div>
        <div className="kv-row"><dt>Commercial use</dt><dd>{show(commercial)}</dd></div>
        <div className="kv-row"><dt>Size</dt><dd className="num">{show(ds.size || ds.size_gb || ds.num_samples)}</dd></div>
      </dl>
      {tags.length > 0 && (
        <ul className="tags" aria-label="Relevance">
          {tags.map((t, i) => (
            <li key={i} className="tag">{typeof t === "string" ? anomalyLabel(t) : show(t)}</li>
          ))}
        </ul>
      )}
      {link && (
        <a className="ds-link" href={link} target="_blank" rel="noreferrer noopener">
          Source ↗
        </a>
      )}
    </li>
  );
}

function Procedure({ p }) {
  const kind = p.anomaly_type || p.anomaly || p.event_type || p.type || p.name;
  const steps = asList(p.immediate_actions || p.actions || p.steps);
  const sources = asList(p.sources || p.references);
  return (
    <li className="proc">
      <h3 className="proc-name">{p.title || anomalyLabel(kind)}</h3>
      {steps.length ? (
        <ol className="actions">
          {steps.map((s, i) => (
            <li key={i}>{isScalar(s) ? show(s) : s.text || s.action || JSON.stringify(s)}</li>
          ))}
        </ol>
      ) : (
        <p className="micro">No immediate actions listed.</p>
      )}
      {sources.length > 0 && (
        <p className="micro">
          Sources:{" "}
          {sources.map((s, i) => {
            const label = isScalar(s) ? show(s) : s.title || s.name || s.url;
            const href = !isScalar(s) && s.url ? s.url : typeof s === "string" && /^https?:/.test(s) ? s : null;
            return (
              <span key={i}>
                {i > 0 && "; "}
                {href ? <a href={href} target="_blank" rel="noreferrer noopener">{label}</a> : label}
              </span>
            );
          })}
        </p>
      )}
    </li>
  );
}

function ObjectTable({ rows, caption }) {
  const cols = Array.from(rows.reduce((set, r) => { Object.keys(r).forEach((k) => isScalar(r[k]) && set.add(k)); return set; }, new Set()));
  if (!cols.length) return null;
  return (
    <div className="table-wrap">
      <table className="table">
        {caption && <caption>{caption}</caption>}
        <thead><tr>{cols.map((c) => <th key={c} scope="col">{c.replace(/_/g, " ")}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>{cols.map((c) => <td key={c} className={typeof r[c] === "number" ? "num" : undefined}>{show(r[c])}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Benchmark({ data }) {
  if (!data || (typeof data === "object" && !Array.isArray(data) && !Object.keys(data).length)) return null;
  if (Array.isArray(data)) return <ObjectTable rows={data.filter((r) => r && typeof r === "object")} />;
  const scalars = Object.entries(data).filter(([, v]) => isScalar(v));
  const tables = Object.entries(data).filter(([, v]) => Array.isArray(v) && v.some((r) => r && typeof r === "object"));
  const nested = Object.entries(data).filter(([, v]) => v && typeof v === "object" && !Array.isArray(v));
  return (
    <div className="bench">
      {scalars.length > 0 && (
        <dl className="kv">
          {scalars.map(([k, v]) => (
            <div key={k} className="kv-row"><dt>{k.replace(/_/g, " ")}</dt><dd className="num">{show(v)}</dd></div>
          ))}
        </dl>
      )}
      {tables.map(([k, v]) => <ObjectTable key={k} caption={k.replace(/_/g, " ")} rows={v.filter((r) => r && typeof r === "object")} />)}
      {nested.map(([k, v]) => {
        const inner = Object.entries(v);
        const rows = inner.every(([, iv]) => iv && typeof iv === "object" && !Array.isArray(iv))
          ? inner.map(([ik, iv]) => ({ name: ik, ...iv }))
          : [Object.fromEntries(inner)];
        return <ObjectTable key={k} caption={k.replace(/_/g, " ")} rows={rows} />;
      })}
    </div>
  );
}

const pct = (v) => (typeof v === "number" ? `${Math.round(v * 100)}%` : "—");
const num = (v, d = 2) => (typeof v === "number" ? v.toFixed(d) : "—");

function ResultCard({ label, title, rows, note }) {
  return (
    <li className="ds-card">
      <p className="micro">{label}</p>
      <h3 className="ds-name">{title}</h3>
      <dl className="kv compact">
        {rows.map(([k, v]) => (
          <div key={k} className="kv-row"><dt>{k}</dt><dd className="num">{v}</dd></div>
        ))}
      </dl>
      {note && <p className="micro">{note}</p>}
    </li>
  );
}

function Results({ data }) {
  const s = data?.synthetic_benchmark;
  const t = data?.trained_model;
  const a = data?.ai_analyst;
  return (
    <ul className="ds-grid">
      <ResultCard
        label="Classical detectors"
        title="Synthetic engine-room benchmark"
        rows={s ? [["Precision", num(s.micro_precision)], ["Recall", num(s.micro_recall)], ["F1", num(s.micro_f1)],
          ["False alarms on negatives", show(s.false_alarms_on_negative_clips)]] : [["Status", "Not run yet"]]}
        note="Generated clips with exact labels; optimistic by design."
      />
      <ResultCard
        label="Trained model"
        title="YOLO fire/smoke on real D-Fire test images"
        rows={t ? [["mAP@50", num(t.mAP50)], ["mAP@50-95", num(t.mAP50_95)], ["Precision", num(t.precision)], ["Recall", num(t.recall)]]
          : [["Status", "Training — not exported yet"]]}
        note="Real photos (mostly outdoor), CC0 dataset."
      />
      <ResultCard
        label="AI analyst"
        title="Alarm verification on real photos"
        rows={a ? [["Confirms true alarms", pct(a.confirm_rate_on_true_alarms)], ["Rejects false alarms", pct(a.reject_rate_on_false_alarms)],
          ["Strict accuracy", pct(a.accuracy_strict)], ["Latency p50", a.latency_ms_p50 ? `${(a.latency_ms_p50 / 1000).toFixed(1)} s` : "—"]]
          : [["Status", "Evaluation not run yet"]]}
        note={a ? `${a.model} · ${a.n_ok} images` : "Vision-language model via Nebius Token Factory."}
      />
    </ul>
  );
}

export default function Data() {
  const [datasets] = usePoll(api.datasets, 0);
  const [knowledge] = usePoll(api.knowledge, 0);
  const [bench] = usePoll(api.benchmark, 0);
  const [evals] = usePoll(api.evaluations, 15000);

  const dsList = pickArray(datasets.data, "datasets");
  const procs = pickArray(knowledge.data, "procedures");
  const benchData = bench.data;
  const benchEmpty = !benchData || (typeof benchData === "object" && !Array.isArray(benchData) && !Object.keys(benchData).length) || (Array.isArray(benchData) && !benchData.length);

  return (
    <div className="data-page">
      <section className="panel">
        <PanelHead label="GET /evaluations" title="Results at a glance" />
        {evals.ok === false ? (
          <Empty title="Results unavailable — backend offline">Headline numbers come from GET /evaluations.</Empty>
        ) : (
          <Results data={evals.data} />
        )}
      </section>

      <section className="panel">
        <PanelHead label="GET /datasets" title={`Dataset catalog${dsList.length ? ` (${dsList.length})` : ""}`} />
        {!dsList.length ? (
          <Empty title={datasets.ok === false ? "Catalog unavailable — backend offline" : datasets.ok === null ? "Loading catalog…" : "No datasets catalogued"}>
            Entries come from datasets/catalog/catalog.json on the backend.
          </Empty>
        ) : (
          <ul className="ds-grid">{dsList.map((ds, i) => <DatasetCard key={ds.name || i} ds={ds} />)}</ul>
        )}
      </section>

      <div className="page-grid two">
        <section className="panel">
          <PanelHead label="GET /knowledge" title="Response procedures" />
          {!procs.length ? (
            <Empty title={knowledge.ok === false ? "Procedures unavailable — backend offline" : knowledge.ok === null ? "Loading procedures…" : "No procedures loaded"}>
              Procedures come from datasets/knowledge/yacht_safety_procedures.json.
            </Empty>
          ) : (
            <ul className="proc-list">{procs.map((p, i) => <Procedure key={i} p={p} />)}</ul>
          )}
        </section>

        <section className="panel">
          <PanelHead label="GET /benchmark" title="Benchmark results" />
          {benchEmpty ? (
            <Empty title={bench.ok === false ? "Results unavailable — backend offline" : bench.ok === null ? "Loading results…" : "No benchmark run yet"}>
              Results appear once datasets/synthetic/results.json exists.
            </Empty>
          ) : (
            <Benchmark data={benchData} />
          )}
        </section>
      </div>
    </div>
  );
}
