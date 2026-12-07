import { useEffect } from "react"
import { toast } from "sonner"
import { ackEvent, postDetection, resolveCamera } from "@/lib/api"
import { LABELS, type Camera, type Confirmed, type DetClass, type LiveBox, type Track } from "@/lib/types"
import { videoFor } from "@/lib/videos"
import { isAlarm, useTwin } from "@/store"

/** Boxes on screen for a camera at video time t. */
export function boxesAt(track: Track | null | undefined, t: number): LiveBox[] {
  if (!track) return []
  if (track.spans?.length) return track.spans.filter((s) => t >= s.from && t < s.to)
  const f = track.frames
  if (!f.length) return []
  let lo = 0, hi = f.length - 1
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (f[mid].t <= t) lo = mid; else hi = mid - 1 }
  const gap = 1.5 / (track.sample_fps ?? 8)
  return f[lo].t <= t && t - f[lo].t <= gap ? f[lo].boxes : []
}

// ------------------------------------------------------------------ sound and tab title
let ac: AudioContext | null = null
let chimeTimer: number | undefined
let titleTimer: number | undefined
const baseTitle = document.title

export function unlockAudio() {
  if (!ac) try { ac = new AudioContext() } catch { /* no audio */ }
}

function chimeOnce() {
  if (!ac) return
  ;[880, 660, 880].forEach((f, i) => {
    const o = ac!.createOscillator(), g = ac!.createGain(), at = ac!.currentTime + i * 0.22
    o.type = "square"; o.frequency.value = f
    g.gain.setValueAtTime(0.0001, at); g.gain.exponentialRampToValueAtTime(0.09, at + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, at + 0.2)
    o.connect(g).connect(ac!.destination); o.start(at); o.stop(at + 0.21)
  })
}

function startAlerting(title: string) {
  stopAlerting()
  chimeOnce()
  chimeTimer = window.setInterval(chimeOnce, 4000)
  let on = false
  titleTimer = window.setInterval(() => { document.title = (on = !on) ? title : baseTitle }, 800)
}

export function stopAlerting() {
  window.clearInterval(chimeTimer); window.clearInterval(titleTimer)
  document.title = baseTitle
}

// ------------------------------------------------------------------ raising, acknowledging, resolving
export async function raiseDetection(cam: Camera, c: Pick<Confirmed, "cls" | "conf" | "box"> & { first_t?: number; t?: number },
  source: "model" | "hand-timed" | "simulated", model: string | null = null) {
  const s = useTwin.getState()
  const key = `${cam.id}:${c.cls}`
  const fresh = s.raise({
    key, camera: cam.id, cls: c.cls, source, firstVideoT: source === "simulated" ? null : (cam.extra?.first_sign_t ?? c.first_t ?? null), confirmedVideoT: c.t ?? null,
    startedAt: performance.now(), eventId: null, acked: false,
  })
  if (!fresh) return
  const label = LABELS[c.cls]
  const where = cam.space.toLowerCase()
  s.addLog({ camera: cam.id, cls: c.cls, title: `${label}, ${cam.name}`, detail: `${cam.space}, confidence ${c.conf.toFixed(2)}${source === "simulated" ? ", simulated" : source === "hand-timed" ? ", hand-timed" : ""}` })
  const alarm = isAlarm(c.cls)
  ;(alarm ? toast.error : toast.warning)(`${label} in the ${where}`, {
    id: key,
    description: `${cam.name}. Confirmed in 3 of 5 frames.`,
    duration: alarm ? Infinity : 8000,
    action: { label: "Show", onClick: () => { useTwin.getState().setView("cameras"); useTwin.getState().select(cam.id) } },
  })
  startAlerting(`${label.toUpperCase()}, ${cam.name}`)
  const res = await postDetection({
    camera: cam.id, cls: c.cls, conf: c.conf, box: c.box, source: source === "model" ? "model" : "simulated",
    video_t: c.t ?? null, model,
  })
  if (res?.event?.id) useTwin.getState().setEventId(key, res.event.id)
}

export function acknowledge() {
  const s = useTwin.getState()
  s.incidents.filter((i) => !i.acked && i.eventId).forEach((i) => void ackEvent(i.eventId!))
  s.ack()
  stopAlerting()
  s.addLog({ camera: "", cls: "cleared", title: "Acknowledged", detail: "The alarm stays up until it is marked resolved." })
}

export function resolveAll() {
  const s = useTwin.getState()
  if (!s.incidents.length) return
  s.incidents.forEach((i) => toast.dismiss(i.key))
  void resolveCamera()
  s.resolveAll()
  stopAlerting()
  s.addLog({ camera: "", cls: "cleared", title: "Resolved", detail: "All camera alarms cleared." })
}

export function simulate(cls: DetClass) {
  const s = useTwin.getState()
  const cam = s.cameras.find((c) => c.id === s.selected) ?? s.cameras[0]
  if (!cam) return
  const box = SIM_BOX[cls]
  s.simulate(cam.id, { cls, conf: 0.88, box })
  void raiseDetection(cam, { cls, conf: 0.88, box }, "simulated")
}

const SIM_BOX: Record<DetClass, [number, number, number, number]> = {
  fire: [0.55, 0.35, 0.18, 0.28], smoke: [0.45, 0.05, 0.35, 0.4], sparks: [0.2, 0.4, 0.1, 0.16],
  water: [0.05, 0.75, 0.5, 0.22], alarm_beacon: [0.86, 0.04, 0.08, 0.12],
}

// ------------------------------------------------------------------ the replay loop
/** Watches each camera's video and raises an alarm when playback crosses a confirmed detection. */
export function useDetectionLoop() {
  const cameras = useTwin((s) => s.cameras)
  const tracks = useTwin((s) => s.tracks)
  useEffect(() => {
    const last: Record<string, number> = {}
    let raf = 0
    const tick = () => {
      for (const cam of cameras) {
        const tr = tracks[cam.id]
        if (!cam.url || !tr?.confirmed.length) continue
        const t = videoFor(cam.url).currentTime
        const prev = last[cam.id] ?? t
        if (t >= prev) {
          for (const c of tr.confirmed) if (c.t > prev && c.t <= t) void raiseDetection(cam, c, tr.hand_timed ? "hand-timed" : "model", tr.model)
        }
        last[cam.id] = t
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [cameras, tracks])
}
