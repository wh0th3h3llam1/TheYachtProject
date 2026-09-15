import { useMemo } from "react";
import { ZONES, inferZone, sevInfo, zoneFromText } from "../lib/alarm.js";
import { PriorityShape } from "./Priority.jsx";

// ~30 m motor yacht from above, bow at top. viewBox 0 0 200 520.
const HULL =
  "M100 8C128 30 160 92 172 170C177 205 178 240 178 280L178 448Q178 474 156 478L44 478Q22 474 22 448L22 280C22 240 23 205 28 170C40 92 72 30 100 8Z";

const GEOM = {
  fore_deck: { rect: [0, 0, 200, 150], label: [100, 118], cam: [100, 136] },
  bridge: { rect: [0, 150, 200, 66], label: [100, 186], cam: [150, 205] },
  salon: { rect: [0, 216, 200, 104], label: [100, 262], cam: [150, 305] },
  engine_room: { rect: [0, 320, 200, 100], label: [100, 346], cam: [150, 372] },
  bilge: { rect: [56, 392, 88, 22], label: [100, 407], cam: [50, 403] },
  aft_deck: { rect: [0, 420, 200, 62], label: [100, 446], cam: [150, 466] }
};

const ORDER = ["fore_deck", "bridge", "salon", "engine_room", "aft_deck", "bilge"];

function Camera({ x, y, selected, label, onClick }) {
  return (
    <g className={`cam-marker${selected ? " is-selected" : ""}`} transform={`translate(${x} ${y})`} onClick={onClick}>
      <title>{label}</title>
      {selected && <circle r="11" className="cam-ring" />}
      <rect x="-7" y="-4.5" width="10" height="9" rx="1.5" className="cam-body" />
      <path d="M3 -2.5 8 -5V5L3 2.5Z" className="cam-body" />
    </g>
  );
}

export default function DeckPlan({ alerts, videos, selectedCamera, onSelectCamera, zoneFilter, onZone }) {
  const zoneStats = useMemo(() => {
    const out = {};
    ZONES.forEach((z) => (out[z.id] = { worst: null, active: 0, open: 0 }));
    (alerts || []).forEach((a) => {
      const z = inferZone(a);
      if (!z || !out[z]) return;
      if (a.status !== "resolved") out[z].open += 1;
      if (a.status !== "active") return;
      out[z].active += 1;
      if (!out[z].worst || sevInfo(a.severity).rank > sevInfo(out[z].worst).rank) out[z].worst = a.severity;
    });
    return out;
  }, [alerts]);

  const cams = useMemo(() => {
    const perZone = {};
    return (videos || [])
      .map((v) => {
        const zone = v.zone || zoneFromText(v.filename);
        if (!zone || !GEOM[zone]) return null;
        const idx = (perZone[zone] = (perZone[zone] || 0) + 1) - 1;
        const [cx, cy] = GEOM[zone].cam;
        return { filename: v.filename, x: cx + (idx % 2 ? -100 : 0) + (idx > 1 ? 22 : 0), y: cy, zone };
      })
      .filter(Boolean);
  }, [videos]);

  return (
    <div className="deck">
      <svg className="deck-svg" viewBox="0 0 200 520" role="img" aria-label="Deck plan of the yacht, bow at top. Zones are tinted by the worst active alarm.">
        <defs>
          <clipPath id="hull-clip">
            <path d={HULL} />
          </clipPath>
          <pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="6" className="hatch-line" />
          </pattern>
        </defs>

        <path d={HULL} className="hull-shadow" transform="translate(2 3)" />
        <g clipPath="url(#hull-clip)">
          {ORDER.map((id) => {
            const g = GEOM[id];
            const st = zoneStats[id];
            const sev = st.worst ? sevInfo(st.worst).key : "none";
            return (
              <g
                key={id}
                className={`zone sev-${sev}${zoneFilter === id ? " is-filtered" : ""}${st.worst ? " has-active" : ""}`}
                onClick={() => onZone(zoneFilter === id ? null : id)}
              >
                <rect x={g.rect[0]} y={g.rect[1]} width={g.rect[2]} height={g.rect[3]} className="zone-fill" rx={id === "bilge" ? 3 : 0} />
                {id === "bilge" && <rect x={g.rect[0]} y={g.rect[1]} width={g.rect[2]} height={g.rect[3]} fill="url(#hatch)" rx="3" />}
              </g>
            );
          })}
          {/* structure details */}
          <line x1="100" y1="20" x2="100" y2="140" className="detail dashed" />
          <circle cx="100" cy="70" r="7" className="detail" />
          <path d="M44 162Q100 150 156 162L156 172Q100 162 44 172Z" className="detail solid-soft" />
          <rect x="70" y="182" width="60" height="14" rx="2" className="detail" />
          <rect x="40" y="232" width="34" height="56" rx="4" className="detail" />
          <rect x="126" y="236" width="34" height="22" rx="3" className="detail" />
          <rect x="64" y="332" width="26" height="46" rx="2" className="detail solid-soft" />
          <rect x="110" y="332" width="26" height="46" rx="2" className="detail solid-soft" />
          <line x1="40" y1="438" x2="160" y2="438" className="detail dashed" />
        </g>
        <path d={HULL} className="hull-line" />
        <rect x="34" y="482" width="132" height="18" rx="3" className={`platform sev-${zoneStats.aft_deck.worst ? sevInfo(zoneStats.aft_deck.worst).key : "none"}`} onClick={() => onZone(zoneFilter === "aft_deck" ? null : "aft_deck")} />

        {ORDER.map((id) => {
          const g = GEOM[id];
          const st = zoneStats[id];
          const z = ZONES.find((zz) => zz.id === id);
          return (
            <g key={`l-${id}`} className="zone-label" pointerEvents="none">
              <text x={g.label[0]} y={g.label[1]} textAnchor="middle" className={id === "bilge" ? "zl small" : "zl"}>
                {z.label.toUpperCase()}
              </text>
              {st.worst && id !== "bilge" && (
                <g transform={`translate(${g.label[0] - 18} ${g.label[1] + 5})`} className={`zone-flag${st.worst ? " flashing" : ""}`}>
                  <g transform="scale(0.8)">
                    <PriorityShape severity={st.worst} size={16} />
                  </g>
                  <text x="18" y="11" className="zl-count">{st.active}</text>
                </g>
              )}
              {st.worst && id === "bilge" && (
                <text x={g.label[0] + 34} y={g.label[1]} className="zl-count">!{st.active}</text>
              )}
            </g>
          );
        })}

        {cams.map((c) => (
          <Camera
            key={c.filename}
            x={c.x}
            y={c.y}
            label={`Camera ${c.filename}`}
            selected={selectedCamera === c.filename}
            onClick={() => onSelectCamera && onSelectCamera(c.filename)}
          />
        ))}

        <text x="100" y="514" textAnchor="middle" className="zl tiny">STERN · SWIM PLATFORM</text>
      </svg>

      <ul className="zone-legend" aria-label="Filter alarms by zone">
        {ZONES.map((z) => {
          const st = zoneStats[z.id];
          return (
            <li key={z.id}>
              <button type="button" className="zone-btn" aria-pressed={zoneFilter === z.id} onClick={() => onZone(zoneFilter === z.id ? null : z.id)}>
                <span className="zone-btn-icon">{st.worst ? <PriorityShape severity={st.worst} size={14} /> : <span className="dot-ok" aria-hidden="true" />}</span>
                <span className="zone-btn-name">{z.label}</span>
                <span className="num zone-btn-count" aria-label={`${st.active} unacknowledged, ${st.open} open`}>
                  {st.active}/{st.open}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      <p className="micro">Count: unacknowledged / open. Select a zone to filter the alarm list.</p>
    </div>
  );
}
