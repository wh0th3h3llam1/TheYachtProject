// IEC 62923-style alert vocabulary and shared formatting helpers.

export const SEVERITY = {
  critical: { word: "Alarm", rank: 4, key: "alarm" },
  high: { word: "Warning", rank: 3, key: "warning" },
  medium: { word: "Caution", rank: 2, key: "caution" },
  low: { word: "Advisory", rank: 1, key: "advisory" }
};

export function sevInfo(severity) {
  return SEVERITY[severity] || { word: "Unrated", rank: 0, key: "advisory" };
}

export const DETECTORS = ["smoke", "fire", "leak", "overheating", "abnormal_motion", "person"];

export const ANOMALY_LABEL = {
  smoke: "Smoke",
  fire: "Fire",
  leak: "Leak",
  overheating: "Overheating",
  abnormal_motion: "Abnormal motion",
  person: "Person"
};

export const anomalyLabel = (t) => ANOMALY_LABEL[t] || (t ? String(t).replace(/_/g, " ") : "Unknown");

export const ZONES = [
  { id: "bridge", label: "Bridge" },
  { id: "fore_deck", label: "Fore deck" },
  { id: "salon", label: "Salon" },
  { id: "engine_room", label: "Engine room" },
  { id: "bilge", label: "Bilge" },
  { id: "aft_deck", label: "Aft deck" }
];

export const zoneLabel = (id) => (ZONES.find((z) => z.id === id) || {}).label || (id ? String(id).replace(/_/g, " ") : "Unzoned");

export function zoneFromText(text) {
  const s = String(text || "").toLowerCase();
  if (!s) return null;
  if (s.includes("engine")) return "engine_room";
  if (s.includes("bilge")) return "bilge";
  if (s.includes("aft")) return "aft_deck";
  if (s.includes("fore") || s.includes("bow")) return "fore_deck";
  if (s.includes("bridge") || s.includes("helm")) return "bridge";
  if (s.includes("salon") || s.includes("saloon")) return "salon";
  if (s.includes("deck")) return "aft_deck";
  return null;
}

export const inferZone = (alert) => (alert && alert.zone) || zoneFromText(alert && alert.camera_id);

/** Backend timestamps are naive UTC ("2026-10-06T19:22:06"). */
export function parseTime(iso) {
  if (!iso) return null;
  const hasTz = /[zZ]|[+-]\d\d:?\d\d$/.test(iso);
  const d = new Date(hasTz ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatAge(iso, now = new Date()) {
  const d = parseTime(iso);
  if (!d) return "—";
  const s = Math.max(0, Math.round((now.getTime() - d.getTime()) / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  return `${Math.floor(h / 24)}d`;
}

export function formatStamp(iso) {
  const d = parseTime(iso);
  if (!d) return "—";
  return d.toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

export const pct = (v) => (v == null || Number.isNaN(Number(v)) ? "—" : `${Math.round(Number(v) * 100)}%`);

/** IEC ordering: unacknowledged first, then priority, then newest. */
export function sortAlarms(list) {
  const stRank = { active: 0, acknowledged: 1, resolved: 2 };
  return [...list].sort((a, b) => {
    const s = (stRank[a.status] ?? 3) - (stRank[b.status] ?? 3);
    if (s) return s;
    const r = sevInfo(b.severity).rank - sevInfo(a.severity).rank;
    if (r) return r;
    return (parseTime(b.created_at)?.getTime() || 0) - (parseTime(a.created_at)?.getTime() || 0);
  });
}

export const VERDICT = {
  confirmed: { word: "Confirmed", key: "confirmed" },
  uncertain: { word: "Uncertain", key: "uncertain" },
  likely_false_alarm: { word: "Likely false alarm", key: "false" }
};

export function providerLabel(provider, model) {
  const p = String(provider || "").toLowerCase();
  if (p === "anthropic") return { name: "Claude", model: model || "—" };
  if (p === "nebius") return { name: "Nebius", model: model || "—" };
  if (p === "ollama") return { name: "Ollama", model: model || "—" };
  if (p === "template" || p === "templates" || p === "fallback") return { name: "Offline fallback", model: "templates" };
  return { name: provider || "Unknown", model: model || "—" };
}

/** "1. Do X\n2. Do Y" -> ["Do X", "Do Y"] */
export function splitActions(text) {
  return String(text || "")
    .split(/\r?\n/)
    .map((l) => l.replace(/^\s*(\d+[.)]|[-*•])\s*/, "").trim())
    .filter(Boolean);
}
