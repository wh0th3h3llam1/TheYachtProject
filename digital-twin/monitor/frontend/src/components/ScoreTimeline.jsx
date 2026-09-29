import { useEffect, useMemo, useRef, useState } from "react";
import { DETECTORS, anomalyLabel } from "../lib/alarm.js";
import { drawPaths } from "../lib/motion.js";

const W = 760;
const H = 250;
const PAD = { l: 34, r: 74, t: 14, b: 26 };

function niceStep(span) {
  const raw = span / 6;
  const pow = 10 ** Math.floor(Math.log10(raw || 1));
  const n = raw / pow;
  return (n >= 5 ? 5 : n >= 2 ? 2 : 1) * pow;
}

/** Multi-line detector-score timeline with detected events shaded as spans. */
export default function ScoreTimeline({ timeline, events, duration }) {
  const svgRef = useRef(null);
  const [hidden, setHidden] = useState({});
  const pts = Array.isArray(timeline) ? timeline : [];
  const tMax = Math.max(Number(duration) || 0, pts.length ? Number(pts[pts.length - 1].t) || 0 : 0, 0.001);
  const x = (t) => PAD.l + (Math.max(0, Number(t) || 0) / tMax) * (W - PAD.l - PAD.r);
  const y = (s) => PAD.t + (1 - Math.max(0, Math.min(1, Number(s) || 0))) * (H - PAD.t - PAD.b);

  const series = useMemo(
    () =>
      DETECTORS.map((d) => {
        let peak = 0;
        const path = pts
          .map((p, i) => {
            const v = (p.scores && p.scores[d]) || 0;
            if (v > peak) peak = v;
            return `${i ? "L" : "M"}${x(p.t).toFixed(1)} ${y(v).toFixed(1)}`;
          })
          .join(" ");
        const last = pts.length ? (pts[pts.length - 1].scores || {})[d] || 0 : 0;
        return { d, path, peak, last };
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [timeline, duration]
  );

  useEffect(() => {
    if (svgRef.current) drawPaths(svgRef.current.querySelectorAll(".series-line"));
  }, [timeline]);

  const step = niceStep(tMax);
  const ticks = [];
  for (let t = 0; t <= tMax + 1e-9; t += step) ticks.push(t);

  // spread end labels so they do not collide
  const labels = series
    .filter((s) => !hidden[s.d])
    .map((s) => ({ ...s, ly: y(s.last) }))
    .sort((a, b) => a.ly - b.ly);
  for (let i = 1; i < labels.length; i += 1) {
    if (labels[i].ly - labels[i - 1].ly < 11) labels[i].ly = labels[i - 1].ly + 11;
  }

  return (
    <figure className="timeline">
      <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} className="timeline-svg" role="img" aria-label="Detector scores over time with detected events shaded">
        {(events || []).map((e, i) => (
          <g key={`ev-${i}`} className={`ev-span c-${e.event_type}`}>
            <rect x={x(e.start_s)} y={PAD.t} width={Math.max(2, x(e.end_s) - x(e.start_s))} height={H - PAD.t - PAD.b} />
            <text x={x(e.start_s) + 3} y={PAD.t + 10} className="ev-label">
              {anomalyLabel(e.event_type).toUpperCase()}
            </text>
          </g>
        ))}
        {[0, 0.25, 0.5, 0.75, 1].map((g) => (
          <g key={g}>
            <line x1={PAD.l} x2={W - PAD.r} y1={y(g)} y2={y(g)} className={g === 0.5 ? "grid mid" : "grid"} />
            <text x={PAD.l - 6} y={y(g) + 3} textAnchor="end" className="axis-t">{g.toFixed(2)}</text>
          </g>
        ))}
        {ticks.map((t) => (
          <text key={t} x={x(t)} y={H - 8} textAnchor="middle" className="axis-t">
            {Number(t.toFixed(2))}s
          </text>
        ))}
        {series.map((s) =>
          hidden[s.d] ? null : <path key={s.d} d={s.path} className={`series-line c-${s.d}`} fill="none" />
        )}
        {labels.map((s) => (
          <text key={`lab-${s.d}`} x={W - PAD.r + 6} y={s.ly + 3} className={`end-label c-${s.d}`}>
            {anomalyLabel(s.d)}
          </text>
        ))}
      </svg>
      <figcaption className="legend" aria-label="Toggle detector series">
        {series.map((s) => (
          <button key={s.d} type="button" className={`legend-btn c-${s.d}`} aria-pressed={!hidden[s.d]} onClick={() => setHidden((h) => ({ ...h, [s.d]: !h[s.d] }))}>
            <span className="swatch" aria-hidden="true" />
            {anomalyLabel(s.d)}
            <span className="num dim">peak {s.peak.toFixed(2)}</span>
          </button>
        ))}
      </figcaption>
    </figure>
  );
}
