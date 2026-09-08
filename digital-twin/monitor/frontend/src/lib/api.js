import axios from "axios";

/** Backend base URL. Exported so <img> sources (MJPEG stream, evidence) can be built. */
export const API_BASE = String(import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000").replace(/\/+$/, "");

const client = axios.create({ baseURL: API_BASE, timeout: 8000 });

function describeError(err) {
  if (err && err.response) {
    const detail = err.response.data && err.response.data.detail;
    const text = typeof detail === "string" ? detail : "";
    return `HTTP ${err.response.status}${text ? ` · ${text}` : ""}`;
  }
  if (err && err.code === "ECONNABORTED") return "Request timed out";
  return "Backend unreachable";
}

/** Every call resolves to { ok, data, error } and never throws, so failures become UI state. */
async function safe(request) {
  try {
    const { data } = await request();
    return { ok: true, data, error: null };
  } catch (err) {
    return { ok: false, data: null, error: describeError(err) };
  }
}

const enc = encodeURIComponent;
const LONG = { timeout: 10 * 60 * 1000 };

export const api = {
  health: () => safe(() => client.get("/health", { timeout: 4000 })),
  alerts: (params = { limit: 200 }) => safe(() => client.get("/alerts", { params })),
  alert: (id) => safe(() => client.get(`/alerts/${id}`)),
  acknowledge: (id) => safe(() => client.put(`/alerts/${id}/acknowledge`)),
  resolve: (id) => safe(() => client.put(`/alerts/${id}/resolve`)),
  simulate: (body) => safe(() => client.post("/simulate-detection", body)),
  processVideo: (file) => {
    const form = new FormData();
    form.append("file", file);
    return safe(() => client.post("/process-video", form, LONG));
  },
  videos: () => safe(() => client.get("/videos")),
  analyzeSample: (filename) => safe(() => client.post(`/videos/${enc(filename)}/analyze`, null, LONG)),
  streamStatus: (filename) => safe(() => client.get(`/stream/${enc(filename)}/status`, { timeout: 3000 })),
  stats: () => safe(() => client.get("/stats")),
  datasets: () => safe(() => client.get("/datasets")),
  knowledge: () => safe(() => client.get("/knowledge")),
  benchmark: () => safe(() => client.get("/benchmark")),
  evaluations: () => safe(() => client.get("/evaluations"))
};

export const streamUrl = (filename) => `${API_BASE}/stream/${enc(filename)}`;

export function assetUrl(path) {
  if (!path) return null;
  if (/^https?:\/\//i.test(path)) return path;
  return `${API_BASE}${path.startsWith("/") ? "" : "/"}${path}`;
}
