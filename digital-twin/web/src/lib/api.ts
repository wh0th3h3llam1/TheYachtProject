import { controlRoom } from "./control-room"
import type { Camera, DetClass, Track } from "./types"

const platformBase = document.querySelector<HTMLMetaElement>('meta[name="eris-platform"]')?.content ?? ""
const localPlayback = Boolean(controlRoom && !platformBase)


/** Used when the twin API is not running, so the camera watch still works as a demo. */
export const FALLBACK_CAMERAS: Camera[] = [
  cam("cam1", "CAM 1", "Main engine room", "eisenhower-engine-fire", [0, 0, 1, 1], false, "cam1.json",
    "President Eisenhower engine room CCTV, 28 Apr 2021 (news footage)"),
  cam("cam2", "CAM 2", "Aux boiler flat", "eisenhower-engine-fire", [0.335, 0.34, 0.665, 0.66], false, "cam2.json",
    "President Eisenhower aux boiler CCTV, inset of the same recording"),
  cam("cam3", "CAM 3", "Engine room", "yacht-engine-room", [0, 0, 1, 1], false, null,
    "Superyacht engine room, CO2 system demonstration video"),
  cam("cam4", "CAM 4", "Genset bay", "yacht-engine-room", [0, 0, 1, 1], true, null,
    "Placeholder, the CAM 3 footage mirrored"),
]

function cam(id: string, name: string, space: string, file: string, crop: Camera["crop"], mirror: boolean,
  track: string | null, credit: string): Camera {
  return {
    id, name, space, src: `${file}.mp4`, url: `/media/${file}.mp4`, poster_url: `/media/${file}.jpg`, crop, mirror,
    stand_in: true, credit, track_url: track ? `/media/tracks/${track}` : null,
    extra: file === "eisenhower-engine-fire" ? { first_sign_t: 8.0 } : {},
  }
}

export async function loadCameras(): Promise<{ cameras: Camera[]; online: boolean }> {
  if (localPlayback) return { cameras: FALLBACK_CAMERAS, online: false }
  try {
    const r = await fetch(platformBase + "/api/vision/cameras")
    if (!r.ok) throw new Error(String(r.status))
    const cameras = (await r.json()) as Camera[]
    if (cameras.length) return { cameras, online: true }
  } catch { /* API not running: demo mode */ }
  return { cameras: FALLBACK_CAMERAS, online: false }
}

export async function loadTrack(url: string | null): Promise<Track | null> {
  if (!url) return null
  try {
    const r = await fetch(url)
    return r.ok ? ((await r.json()) as Track) : null
  } catch {
    return null
  }
}

export async function postDetection(body: {
  camera: string; cls: DetClass; conf: number; box: number[]; source: "model" | "simulated"; video_t?: number | null; model?: string | null
}): Promise<{ event: { id: number } | null } | null> {
  if (localPlayback) return null // Playback annotations belong to this browser.
  try {
    const r = await fetch(platformBase + "/api/vision/detections", {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    })
    return r.ok ? await r.json() : null
  } catch {
    return null
  }
}

export async function ackEvent(id: number) {
  try { await fetch(`${platformBase}/api/events/${id}/ack`, { method: "POST" }) } catch { /* offline */ }
}

export async function resolveCamera(camera?: string) {
  if (localPlayback) return
  try { await fetch(`${platformBase}/api/vision/resolve${camera ? `?camera=${encodeURIComponent(camera)}` : ""}`, { method: "POST" }) } catch { /* offline */ }
}

export async function ask(question: string): Promise<string> {
  try {
    const r = await fetch(platformBase + "/api/ask", {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ question }),
    })
    if (!r.ok) {
      const e = await r.json().catch(() => ({}))
      return e.detail ?? "The twin could not answer just now."
    }
    const j = await r.json()
    return j.answer ?? "No answer."
  } catch {
    return "The twin API isn't running, so I can't read the database. Start it with docker compose and ask again."
  }
}
