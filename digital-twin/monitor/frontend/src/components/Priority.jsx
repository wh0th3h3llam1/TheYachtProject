import { sevInfo } from "../lib/alarm.js";

/** Severity shape: Alarm = triangle, Warning = circle, Caution = square, Advisory = diamond. */
export function PriorityShape({ severity, size = 16 }) {
  const { key } = sevInfo(severity);
  const mark =
    key === "advisory" ? (
      <>
        <rect x="7.1" y="7" width="1.8" height="4.6" rx="0.4" className="glyph" />
        <circle cx="8" cy="5.1" r="1" className="glyph" />
      </>
    ) : (
      <>
        <rect x="7.1" y={key === "alarm" ? 5.6 : 4.2} width="1.8" height="4.8" rx="0.4" className="glyph" />
        <circle cx="8" cy={key === "alarm" ? 12.2 : 11.6} r="1" className="glyph" />
      </>
    );
  return (
    <svg className={`prio-shape sev-${key}`} width={size} height={size} viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      {key === "alarm" && <path d="M8 1.2 15.2 14.4H.8Z" className="body" />}
      {key === "warning" && <circle cx="8" cy="8" r="7" className="body" />}
      {key === "caution" && <rect x="1.2" y="1.2" width="13.6" height="13.6" rx="1" className="body" />}
      {key === "advisory" && <path d="M8 .8 15.2 8 8 15.2.8 8Z" className="body" />}
      {mark}
    </svg>
  );
}

/** Shape + word, never colour alone. */
export function PriorityTag({ severity, compact = false }) {
  const info = sevInfo(severity);
  return (
    <span className={`prio-tag sev-${info.key}${compact ? " compact" : ""}`}>
      <PriorityShape severity={severity} />
      <span className="prio-word">{info.word}</span>
    </span>
  );
}

export function StateWord({ status }) {
  const map = { active: "Unack", acknowledged: "Ack", resolved: "Resolved" };
  return <span className={`state-word st-${status || "unknown"}`}>{map[status] || status || "—"}</span>;
}
