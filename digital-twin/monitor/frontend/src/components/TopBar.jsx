import { NavLink } from "react-router-dom";
import { useNow } from "../lib/usePoll.js";
import { providerLabel } from "../lib/alarm.js";

const MODES = [
  { id: "day", label: "Day" },
  { id: "dusk", label: "Dusk" },
  { id: "night", label: "Night" }
];

const NAV = [
  { to: "/", label: "Watch", end: true },
  { to: "/forensics", label: "Forensics" },
  { to: "/alarms", label: "Alarms" },
  { to: "/data", label: "Data" },
  { to: "/system", label: "System" }
];

function two(n) {
  return String(n).padStart(2, "0");
}

function Clock() {
  const now = useNow(1000);
  const utc = `${two(now.getUTCHours())}:${two(now.getUTCMinutes())}:${two(now.getUTCSeconds())}`;
  const local = `${two(now.getHours())}:${two(now.getMinutes())}:${two(now.getSeconds())}`;
  return (
    <div className="clock" aria-label={`Time ${utc} UTC, ${local} local`}>
      <div className="clock-row">
        <span className="clock-k">UTC</span>
        <span className="num clock-v">{utc}</span>
      </div>
      <div className="clock-row">
        <span className="clock-k">LT</span>
        <span className="num clock-v dim">{local}</span>
      </div>
    </div>
  );
}

export default function TopBar({ health, online, mode, onMode, unackCount }) {
  const llm = health && health.llm;
  const prov = llm ? providerLabel(llm.provider, llm.model) : null;
  const linkState = online === null ? "connecting" : online ? "online" : "offline";
  const linkWord = online === null ? "Connecting" : online ? "Online" : "Offline";

  return (
    <header className="topbar">
      <div className="topbar-row">
        <div className="brand">
          <svg className="brand-mark" width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">
            <path d="M17 3c5 4 8 10 8 17v8a2 2 0 0 1-2 2H11a2 2 0 0 1-2-2v-8c0-7 3-13 8-17Z" fill="none" stroke="currentColor" strokeWidth="1.6" />
            <path d="M12 15h10M12 21h10" stroke="currentColor" strokeWidth="1.2" />
            <circle cx="17" cy="25.5" r="1.6" fill="currentColor" />
          </svg>
          <div>
            <p className="eyebrow">Marine AI Suite</p>
            <h1 className="brand-title">Yacht Safety &amp; Surveillance</h1>
          </div>
        </div>

        <div className="status-cluster">
          <div className={`pill link-${linkState}`} role="status" aria-live="polite" title={health && health.version ? `Backend v${health.version}` : undefined}>
            <span className="pill-dot" aria-hidden="true" />
            <span className="pill-k">Backend</span>
            <span className="pill-v">{linkWord}</span>
          </div>

          <div className={`pill ai-pill${llm && llm.available === false ? " ai-degraded" : ""}`} title={llm && llm.reason ? llm.reason : undefined}>
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
              <rect x="2" y="2" width="10" height="10" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.3" />
              <path d="M5 5h4v4H5z" fill="currentColor" />
            </svg>
            <span className="pill-k">AI analyst</span>
            <span className="pill-v">{prov ? `${prov.name} · ${prov.model}` : online === false ? "Unavailable" : "—"}</span>
          </div>

          {unackCount > 0 && (
            <div className="pill unack-pill" role="status">
              <span className="num">{unackCount}</span>
              <span className="pill-k">unacknowledged</span>
            </div>
          )}

          <Clock />

          <div className="mode-toggle" role="group" aria-label="Display mode">
            {MODES.map((m) => (
              <button key={m.id} type="button" className="mode-btn" aria-pressed={mode === m.id} onClick={() => onMode(m.id)}>
                {m.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <nav className="nav" aria-label="Console sections">
        {NAV.map((n) => (
          <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => `nav-link${isActive ? " is-current" : ""}`}>
            {n.label}
          </NavLink>
        ))}
      </nav>
    </header>
  );
}
