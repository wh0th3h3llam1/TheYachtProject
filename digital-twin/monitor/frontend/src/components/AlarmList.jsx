import { useLayoutEffect, useRef } from "react";
import { useNow } from "../lib/usePoll.js";
import { anomalyLabel, formatAge, inferZone, pct, zoneLabel, VERDICT } from "../lib/alarm.js";
import { enterStagger } from "../lib/motion.js";
import { PriorityTag, StateWord } from "./Priority.jsx";
import { Empty } from "./Common.jsx";

function AiChip({ alert }) {
  if (alert.llm_status === "pending") return <span className="ai-chip pending">AI reviewing…</span>;
  const v = alert.llm_verdict && VERDICT[alert.llm_verdict];
  if (v) return <span className={`ai-chip v-${v.key}`}>AI: {v.word}</span>;
  return null;
}

/**
 * IEC-style alarm list. `alarms` is already filtered/sorted.
 * Rows that were not present before animate in with a stagger.
 */
export default function AlarmList({ alarms, onAcknowledge, busyId, emptyTitle, emptyBody, onSelect, selectedId }) {
  const now = useNow(1000);
  const listRef = useRef(null);
  const seen = useRef(new Set());

  useLayoutEffect(() => {
    if (!listRef.current) return;
    const fresh = [];
    listRef.current.querySelectorAll("[data-id]").forEach((el) => {
      const id = el.getAttribute("data-id");
      if (!seen.current.has(id)) {
        seen.current.add(id);
        fresh.push(el);
      }
    });
    if (fresh.length) enterStagger(fresh);
  }, [alarms]);


  return (
    <div className="alarm-list-wrap">
      {!alarms.length ? (
        <Empty title={emptyTitle || "No alarms"}>{emptyBody}</Empty>
      ) : null}
      <ol className="alarm-list" ref={listRef} aria-live="polite" aria-relevant="additions" aria-label="Alarm list">
        {alarms.map((a) => {
          const zone = inferZone(a);
          return (
            <li
              key={a.id}
              data-id={a.id}
              className={`alarm-row st-${a.status}${selectedId === a.id ? " is-selected" : ""}`}
              onClick={onSelect ? () => onSelect(a.id) : undefined}
            >
              <div className="alarm-prio">
                <PriorityTag severity={a.severity} />
                <StateWord status={a.status} />
              </div>
              <div className="alarm-main">
                <span className="alarm-type">
                  {onSelect ? (
                    <button type="button" className="link-btn" onClick={(e) => { e.stopPropagation(); onSelect(a.id); }}>
                      {anomalyLabel(a.anomaly_type)}
                    </button>
                  ) : (
                    anomalyLabel(a.anomaly_type)
                  )}
                  {a.source === "simulation" && <span className="drill-tag">Drill</span>}
                </span>
                <span className="alarm-sub">
                  {a.camera_id || "—"} · {zoneLabel(zone)}
                </span>
                <AiChip alert={a} />
              </div>
              <div className="alarm-meta">
                <span className="num" title="Age">{formatAge(a.created_at, now)}</span>
                <span className="num dim" title="Detector confidence">{pct(a.confidence)}</span>
              </div>
              <div className="alarm-act">
                {a.status === "active" && onAcknowledge ? (
                  <button
                    type="button"
                    className="btn ack"
                    disabled={busyId === a.id}
                    onClick={(e) => { e.stopPropagation(); onAcknowledge(a.id); }}
                    aria-label={`Acknowledge ${anomalyLabel(a.anomaly_type)} alarm ${a.id}`}
                  >
                    {busyId === a.id ? "…" : "Ack"}
                  </button>
                ) : (
                  <span className="num dim">#{a.id}</span>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
