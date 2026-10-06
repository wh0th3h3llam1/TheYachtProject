import { useConsole } from "../lib/console-context.js";
import { API_BASE } from "../lib/api.js";
import { anomalyLabel, providerLabel } from "../lib/alarm.js";
import { Empty, PanelHead } from "../components/Common.jsx";

const STACK = [
  ["Console", "React 18 + Vite 5, react-router, anime.js, hand-drawn SVG"],
  ["API", "FastAPI (Python)"],
  ["Store", "SQLite — alerts, evidence references, AI verdicts"],
  ["Detection", "OpenCV classical detectors (colour, motion, thermal, HOG person) fused with a YOLO fire/smoke model fine-tuned on the D-Fire dataset (ONNX)"],
  ["Verification", "Vision-language model reviews each evidence frame (Nebius Token Factory, Gemma 3 27B; Claude and local Ollama supported) with an offline template fallback"]
];

export default function System() {
  const { health, online } = useConsole();
  const h = health.data || {};
  const detectors = Array.isArray(h.detectors) ? h.detectors : [];
  const prov = h.llm ? providerLabel(h.llm.provider, h.llm.model) : null;

  return (
    <div className="page-grid two">
      <section className="panel">
        <PanelHead label="Architecture" title="Current stack" />
        <dl className="kv">
          {STACK.map(([k, v]) => (
            <div key={k} className="kv-row">
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
          <div className="kv-row">
            <dt>API base</dt>
            <dd className="num">{API_BASE}</dd>
          </div>
          <div className="kv-row">
            <dt>Backend</dt>
            <dd>{online === null ? "Connecting…" : online ? `Online${h.version ? ` · v${h.version}` : ""}` : "Offline"}</dd>
          </div>
          <div className="kv-row">
            <dt>AI analyst</dt>
            <dd>
              {prov ? `${prov.name} · ${prov.model}` : "—"}
              {h.llm && h.llm.available === false && h.llm.reason ? ` (unavailable: ${h.llm.reason})` : ""}
            </dd>
          </div>
        </dl>
      </section>

      <section className="panel">
        <PanelHead label="From /health" title="Detectors" />
        {!detectors.length ? (
          <Empty title={online === false ? "Backend offline" : "No detectors reported"}>
            The detector list is read from GET /health when the backend is reachable.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Detector</th>
                  <th scope="col">Event</th>
                  <th scope="col">Method</th>
                  <th scope="col">Input</th>
                </tr>
              </thead>
              <tbody>
                {detectors.map((d, i) => (
                  <tr key={`${d.name}-${i}`}>
                    <td>{d.name || "—"}</td>
                    <td>{anomalyLabel(d.event_type)}</td>
                    <td>{d.method || "—"}</td>
                    <td className="num">{d.input || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
