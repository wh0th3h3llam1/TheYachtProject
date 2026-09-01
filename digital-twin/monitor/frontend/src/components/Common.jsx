import { useEffect, useRef } from "react";
import { tweenValue } from "../lib/motion.js";

export function Empty({ title, children, tone = "neutral" }) {
  return (
    <div className={`empty tone-${tone}`} role="status">
      <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
        <rect x="3.5" y="3.5" width="21" height="21" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="3 3" />
        <path d="M9 14h10" stroke="currentColor" strokeWidth="1.5" />
      </svg>
      <div>
        <p className="empty-title">{title}</p>
        {children && <p className="empty-body">{children}</p>}
      </div>
    </div>
  );
}

export function PanelHead({ label, title, children, as: Tag = "h2" }) {
  return (
    <header className="panel-head">
      <div>
        {label && <p className="eyebrow">{label}</p>}
        <Tag className="panel-title">{title}</Tag>
      </div>
      {children && <div className="panel-tools">{children}</div>}
    </header>
  );
}

/** Number that counts from its previous value to the new one with anime.js. */
export function CountUp({ value, decimals = 0 }) {
  const ref = useRef(null);
  const prev = useRef(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    if (value == null || Number.isNaN(Number(value))) {
      el.textContent = "—";
      return undefined;
    }
    const from = prev.current;
    prev.current = Number(value);
    const anim = tweenValue(from, Number(value), (v) => {
      if (ref.current) ref.current.textContent = v.toFixed(decimals);
    }, 900, "outExpo");
    return () => anim && anim.pause();
  }, [value, decimals]);
  return <span ref={ref} className="num">—</span>;
}

export function Notice({ notice, onClose }) {
  if (!notice) return null;
  return (
    <div className={`notice tone-${notice.tone || "info"}`} role={notice.tone === "error" ? "alert" : "status"}>
      <span>{notice.text}</span>
      {onClose && (
        <button type="button" className="btn ghost tiny" onClick={onClose} aria-label="Dismiss message">
          Dismiss
        </button>
      )}
    </div>
  );
}
