import { create } from "zustand"
import type { Camera, DetClass, Incident, LiveBox, LogEntry, Track } from "@/lib/types"

type View = "bridge" | "cameras"
type Layout = "single" | "grid"

interface State {
  online: boolean
  cameras: Camera[]
  tracks: Record<string, Track | null>
  view: View
  layout: Layout
  selected: string
  /** Boxes added by a Simulate button, drawn until the alarm is resolved. */
  simulated: Record<string, LiveBox>
  incidents: Incident[]
  log: LogEntry[]
  detectionsToday: number
  askOpen: boolean
  setCameras: (c: Camera[], online: boolean) => void
  setTrack: (id: string, t: Track | null) => void
  setView: (v: View) => void
  setLayout: (l: Layout) => void
  select: (id: string) => void
  simulate: (camera: string, box: LiveBox) => void
  raise: (i: Incident) => boolean
  setEventId: (key: string, id: number) => void
  ack: () => void
  resolveAll: () => void
  setControlRoomLog: (entries: LogEntry[]) => void
  addLog: (e: Omit<LogEntry, "id" | "time">) => void
  setAsk: (open: boolean) => void
}

export const useTwin = create<State>((set, get) => ({
  online: false,
  cameras: [],
  tracks: {},
  view: "cameras",
  layout: "single",
  selected: "cam1",
  simulated: {},
  incidents: [],
  log: [],
  detectionsToday: 0,
  askOpen: false,
  setCameras: (cameras, online) => set({ cameras, online }),
  setTrack: (id, t) => set((s) => ({ tracks: { ...s.tracks, [id]: t } })),
  setView: (view) => set({ view }),
  setLayout: (layout) => set({ layout }),
  select: (selected) => set({ selected }),
  simulate: (camera, box) => set((s) => ({ simulated: { ...s.simulated, [camera]: box } })),
  raise: (i) => {
    if (get().incidents.some((x) => x.key === i.key)) return false
    // the newest alarm leads, and its camera comes to the front
    set((s) => ({ incidents: [i, ...s.incidents], selected: i.camera, detectionsToday: s.detectionsToday + 1 }))
    return true
  },
  setEventId: (key, id) => set((s) => ({ incidents: s.incidents.map((x) => (x.key === key ? { ...x, eventId: id } : x)) })),
  ack: () => set((s) => ({ incidents: s.incidents.map((x) => ({ ...x, acked: true })) })),
  resolveAll: () => set({ incidents: [], simulated: {} }),
  setControlRoomLog: (entries) => set((s) => ({
    log: [...s.log.filter((e) => !e.id.startsWith("control-room/")), ...entries]
      .sort((a, b) => b.time.getTime() - a.time.getTime()).slice(0, 60),
  })),
  addLog: (e) => set((s) => ({ log: [{ ...e, id: crypto.randomUUID(), time: new Date() }, ...s.log].slice(0, 60) })),
  setAsk: (askOpen) => set({ askOpen }),
}))

export const isAlarm = (cls: DetClass) => cls === "fire" || cls === "smoke" || cls === "water"
