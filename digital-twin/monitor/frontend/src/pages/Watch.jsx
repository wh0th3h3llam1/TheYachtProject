import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useConsole } from "../lib/console-context.js";
import { api } from "../lib/api.js";
import { usePoll } from "../lib/usePoll.js";
import { inferZone, sortAlarms, zoneLabel } from "../lib/alarm.js";
import DeckPlan from "../components/DeckPlan.jsx";
import AlarmList from "../components/AlarmList.jsx";
import { LiveFeed, ChannelMeters } from "../components/LiveFeed.jsx";
import { CountUp, Notice, PanelHead } from "../components/Common.jsx";

function Kpi({ label, value, decimals, unit, tone }) {
  return (
    <div className={`kpi${tone ? ` tone-${tone}` : ""}`}>
      <span className="kpi-k">{label}</span>
      <span className="kpi-v">
        <CountUp value={value} decimals={decimals} />
        {unit && value != null && <span className="kpi-u">{unit}</span>}
      </span>
    </div>
  );
}

export default function Watch() {
  const { alerts, stats, online, refreshAlerts } = useConsole();
  const [videos] = usePoll(api.videos, 30000);
  const [camera, setCamera] = useState(null);
  const [zone, setZone] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [notice, setNotice] = useState(null);

  const videoList = Array.isArray(videos.data) ? videos.data : [];
  useEffect(() => {
    if (!camera && videoList.length) setCamera(videoList[0].filename);
  }, [camera, videoList]);

  const all = Array.isArray(alerts.data) ? alerts.data : [];
  const open = all.filter((a) => a.status !== "resolved");
  const shown = useMemo(() => sortAlarms(open.filter((a) => !zone || inferZone(a) === zone)), [open, zone]);

  const kpi = {
    active: alerts.data ? open.length : null,
    unack: alerts.data ? all.filter((a) => a.status === "active").length : null,
    critical: alerts.data ? open.filter((a) => a.severity === "critical").length : null,
    verified: stats.data && stats.data.llm && stats.data.llm.done != null ? stats.data.llm.done : alerts.data ? all.filter((a) => a.llm_status === "done").length : null,
    latency: stats.data && stats.data.llm && stats.data.llm.avg_latency_ms != null ? Number(stats.data.llm.avg_latency_ms) / 1000 : null
  };

  async function acknowledge(id) {
    setBusyId(id);
    const res = await api.acknowledge(id);
    setBusyId(null);
    if (!res.ok) setNotice({ tone: "error", text: `Acknowledge failed for #${id}: ${res.error}` });
    else setNotice(null);
    refreshAlerts();
  }

  return (
    <div className="watch">
      <section className="kpi-strip" aria-label="Watch summary">
        <Kpi label="Open alarms" value={kpi.active} />
        <Kpi label="Unacknowledged" value={kpi.unack} tone={kpi.unack ? "alarm" : undefined} />
        <Kpi label="Critical (Alarm)" value={kpi.critical} tone={kpi.critical ? "alarm" : undefined} />
        <Kpi label="AI-verified" value={kpi.verified} />
        <Kpi label="Avg AI latency" value={kpi.latency} decimals={2} unit="s" />
      </section>

      <div className="watch-grid">
        <section className="panel deck-panel" aria-labelledby="deck-h">
          <PanelHead label="Own ship" title={<span id="deck-h">Deck plan</span>}>
            {zone && (
              <button type="button" className="btn ghost tiny" onClick={() => setZone(null)}>
                Clear zone
              </button>
            )}
          </PanelHead>
          <DeckPlan alerts={all} videos={videoList} selectedCamera={camera} onSelectCamera={setCamera} zoneFilter={zone} onZone={setZone} />
        </section>

        <section className="panel feed-panel" aria-labelledby="feed-h">
          <PanelHead label="Surveillance" title={<span id="feed-h">Live feed</span>} />
          <LiveFeed videos={videoList} videosOk={videos.ok} selected={camera} onSelect={setCamera} />
          <ChannelMeters filename={online === false ? null : camera} />
        </section>

        <section className="panel alarm-panel" aria-labelledby="alarm-h">
          <PanelHead label="Alert management" title={<span id="alarm-h">Alarm list</span>}>
            <span className="micro">{zone ? `Zone: ${zoneLabel(zone)}` : "All zones"}</span>
          </PanelHead>
          <Notice notice={notice} onClose={() => setNotice(null)} />
          {alerts.ok === false && alerts.data && <p className="stale">Link lost — showing last known alarms.</p>}
          <AlarmList
            alarms={shown}
            onAcknowledge={acknowledge}
            busyId={busyId}
            emptyTitle={alerts.ok === false && !alerts.data ? "Alarm feed offline" : zone ? `No open alarms in ${zoneLabel(zone)}` : "No open alarms"}
            emptyBody={alerts.ok === false && !alerts.data ? "Waiting for GET /alerts. Retrying every 3 s." : "All monitored zones are quiet."}
          />
          <p className="micro panel-foot">
            <Link to="/alarms">Open full alarm registry →</Link>
          </p>
        </section>
      </div>
    </div>
  );
}
