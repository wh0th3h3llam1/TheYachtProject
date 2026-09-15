import { useEffect, useRef, useState } from "react";
import { api, streamUrl } from "../lib/api.js";
import { DETECTORS, anomalyLabel, zoneLabel, zoneFromText } from "../lib/alarm.js";
import { tweenValue } from "../lib/motion.js";
import { Empty } from "./Common.jsx";

export function LiveFeed({ videos, videosOk, selected, onSelect }) {
  const [failed, setFailed] = useState(false);
  const [nonce, setNonce] = useState(0);
  useEffect(() => setFailed(false), [selected]);
  const current = (videos || []).find((v) => v.filename === selected);

  return (
    <div className="feed">
      <div className="feed-bar">
        <label className="field-inline">
          <span className="field-k">Camera</span>
          <select value={selected || ""} onChange={(e) => onSelect(e.target.value || null)} disabled={!videos || !videos.length}>
            {!videos || !videos.length ? <option value="">No feeds</option> : null}
            {(videos || []).map((v) => (
              <option key={v.filename} value={v.filename}>
                {v.filename} · {v.kind === "thermal" ? "THERMAL" : "RGB"} · {zoneLabel(v.zone || zoneFromText(v.filename))}
              </option>
            ))}
          </select>
        </label>
        {current && (
          <span className="feed-meta num">
            {current.width && current.height ? `${current.width}×${current.height}` : ""}
            {current.fps ? ` · ${Number(current.fps).toFixed(1)} fps` : ""}
          </span>
        )}
      </div>

      <div className="feed-frame">
        {selected && !failed ? (
          <>
            <img
              key={`${selected}-${nonce}`}
              src={streamUrl(selected)}
              alt={`Live annotated feed from ${selected}`}
              onError={() => setFailed(true)}
            />
            <div className="feed-osd" aria-hidden="true">
              <span className="rec">LIVE</span>
              <span>{current && current.kind === "thermal" ? "THERMAL" : "RGB"}</span>
            </div>
          </>
        ) : (
          <div className="feed-empty">
            {selected && failed ? (
              <Empty title="Feed unavailable" tone="warn">
                The stream for {selected} did not respond.{" "}
                <button type="button" className="btn tiny" onClick={() => { setFailed(false); setNonce((n) => n + 1); }}>
                  Retry feed
                </button>
              </Empty>
            ) : (
              <Empty title={videosOk === false ? "No camera feeds — backend offline" : "No camera feeds"}>
                {videosOk === false ? "Feeds appear when GET /videos responds." : "The server has no sample videos registered."}
              </Empty>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function Meter({ name, value, active }) {
  const fillRef = useRef(null);
  const numRef = useRef(null);
  const cur = useRef(0);

  useEffect(() => {
    const target = Math.max(0, Math.min(1, Number(value) || 0));
    const anim = tweenValue(cur.current, target, (v) => {
      cur.current = v;
      if (fillRef.current) fillRef.current.style.transform = `scaleY(${v})`;
      if (numRef.current) numRef.current.textContent = v.toFixed(2);
    }, 650, "outQuad");
    return () => anim && anim.pause();
  }, [value]);

  return (
    <div className={`meter${active ? " is-trip" : ""}`}>
      <span ref={numRef} className="num meter-v">0.00</span>
      <div className="meter-track" role="meter" aria-valuemin={0} aria-valuemax={1} aria-valuenow={Number(value) || 0} aria-label={`${anomalyLabel(name)} score`}>
        <div className="meter-scale" aria-hidden="true">
          <i /><i /><i /><i /><i />
        </div>
        <div ref={fillRef} className="meter-fill" />
        <div className="meter-threshold" aria-hidden="true" />
      </div>
      <span className="meter-k">{anomalyLabel(name)}</span>
      <span className="meter-trip">{active ? "TRIP" : "—"}</span>
    </div>
  );
}

export function ChannelMeters({ filename }) {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    setStatus(null);
    setError(null);
    if (!filename) return undefined;
    let alive = true;
    let timer = null;
    const run = async () => {
      const res = await api.streamStatus(filename);
      if (!alive) return;
      if (res.ok) {
        setStatus(res.data);
        setError(null);
      } else {
        setError(res.error);
      }
      timer = setTimeout(run, 1000);
    };
    run();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [filename]);

  const scores = (status && status.scores) || {};
  const active = (status && status.active) || [];

  return (
    <div className="meters-wrap">
      <div className="meters-head">
        <p className="eyebrow">Detector channels</p>
        <span className="micro num">
          {!filename ? "no feed" : error ? `status: ${error}` : status ? `frame ${status.frame ?? "—"} · t ${status.t != null ? Number(status.t).toFixed(1) : "—"} s` : "waiting…"}
        </span>
      </div>
      <div className={`meters${!filename || error ? " is-idle" : ""}`}>
        {DETECTORS.map((d) => (
          <Meter key={d} name={d} value={scores[d] || 0} active={active.includes(d)} />
        ))}
      </div>
    </div>
  );
}
