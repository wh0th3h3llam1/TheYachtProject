import { useEffect, useMemo, useState } from "react";
import { Link, Route, Routes } from "react-router-dom";
import TopBar from "./components/TopBar.jsx";
import { api } from "./lib/api.js";
import { usePoll } from "./lib/usePoll.js";
import { startAlarmFlasher } from "./lib/motion.js";
import { ConsoleContext } from "./lib/console-context.js";
import Watch from "./pages/Watch.jsx";
import Forensics from "./pages/Forensics.jsx";
import Alarms from "./pages/Alarms.jsx";
import Data from "./pages/Data.jsx";
import System from "./pages/System.jsx";

const MODE_KEY = "yacht.displayMode";

function readMode() {
  try {
    const m = localStorage.getItem(MODE_KEY);
    if (m === "day" || m === "dusk" || m === "night") return m;
  } catch {
    /* storage unavailable */
  }
  return "day";
}

export default function App() {
  const [mode, setMode] = useState(readMode);
  const [health] = usePoll(api.health, 5000);
  const [alerts, refreshAlerts] = usePoll(() => api.alerts({ limit: 200 }), 3000);
  const [stats, refreshStats] = usePoll(api.stats, 5000);

  useEffect(() => {
    document.documentElement.setAttribute("data-mode", mode);
    try {
      localStorage.setItem(MODE_KEY, mode);
    } catch {
      /* storage unavailable */
    }
  }, [mode]);

  useEffect(() => startAlarmFlasher(), []);

  const online = health.ok === null ? null : health.ok && health.data && health.data.status !== "error";

  const ctx = useMemo(
    () => ({
      health,
      alerts,
      stats,
      online,
      refreshAlerts: () => {
        refreshAlerts();
        refreshStats();
      },
      refreshStats
    }),
    [health, alerts, stats, online, refreshAlerts, refreshStats]
  );

  const list = Array.isArray(alerts.data) ? alerts.data : [];
  const unack = list.filter((a) => a.status === "active").length;

  return (
    <ConsoleContext.Provider value={ctx}>
      <a href="#main" className="skip-link">Skip to content</a>
      <div className="shell">
        <TopBar health={health.data} online={online} mode={mode} onMode={setMode} unackCount={unack} />
        {online === false && (
          <div className="offline-banner" role="alert">
            <strong>Backend offline.</strong> No response from the API — panels show empty or last-known data and retry automatically.
          </div>
        )}
        <main id="main" className="main" tabIndex={-1}>
          <Routes>
            <Route path="/" element={<Watch />} />
            <Route path="/forensics" element={<Forensics />} />
            <Route path="/alarms" element={<Alarms />} />
            <Route path="/data" element={<Data />} />
            <Route path="/system" element={<System />} />
            <Route
              path="*"
              element={
                <section className="panel">
                  <p className="eyebrow">Not found</p>
                  <h2 className="panel-title">No such console page</h2>
                  <p>
                    <Link to="/">Return to Watch</Link>
                  </p>
                </section>
              }
            />
          </Routes>
        </main>
      </div>
    </ConsoleContext.Provider>
  );
}
