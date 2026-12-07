export type DetClass = "fire" | "smoke" | "sparks" | "water" | "alarm_beacon"

export const LABELS: Record<DetClass, string> = {
  fire: "Fire",
  smoke: "Smoke",
  sparks: "Sparks",
  water: "Water on the plates",
  alarm_beacon: "Alarm beacon flashing",
}

/** Fill colours for boxes drawn on video. Red is only ever fire, so an alarm never shares a colour. */
export const BOX_COLOR: Record<DetClass, string> = {
  fire: "#ef4444",
  smoke: "#d4d4d8",
  sparks: "#fde047",
  water: "#38bdf8",
  alarm_beacon: "#f59e0b",
}

export type Box = [number, number, number, number] // x, y, w, h as fractions of the frame

export interface Camera {
  id: string
  name: string
  space: string
  src: string
  url: string | null
  poster_url: string | null
  crop: Box
  mirror: boolean
  stand_in: boolean
  credit: string | null
  track_url: string | null
  /** When the incident first shows on screen, if someone has marked it. Detection delay is measured from here. */
  extra?: { first_sign_t?: number }
}

export interface Confirmed {
  camera: string
  cls: DetClass
  t: number
  first_t: number
  conf: number
  box: Box
}

export interface TrackFrame {
  t: number
  boxes: { cls: DetClass; conf: number; box: Box }[]
}

export interface Track {
  camera: string
  model: string | null
  hand_timed?: boolean
  sample_fps?: number
  inference_ms?: { mean: number | null; p95: number | null }
  confirmed: Confirmed[]
  frames: TrackFrame[]
  /** Hand-timed tracks describe boxes as spans instead of per-frame boxes. */
  spans?: { from: number; to: number; cls: DetClass; conf: number; box: Box }[]
}

export interface LiveBox {
  cls: DetClass
  conf: number
  box: Box
}

export interface Incident {
  key: string
  camera: string
  cls: DetClass
  source: "model" | "hand-timed" | "simulated"
  /** When the first sign was on screen, in video seconds (replay) or null for a simulation. */
  firstVideoT: number | null
  confirmedVideoT: number | null
  /** Wall-clock start, used for simulations and once the video loops. */
  startedAt: number
  eventId: number | null
  acked: boolean
}

export interface LogEntry {
  id: string
  time: Date
  camera: string
  cls: DetClass | "cleared" | "monitor"
  title: string
  detail: string
}
