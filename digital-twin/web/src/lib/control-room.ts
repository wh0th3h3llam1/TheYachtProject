import type { DetClass, LogEntry } from "./types"

export const controlRoom = document.querySelector<HTMLMetaElement>('meta[name="eris-control-room"]')?.content

interface MonitorAlert {
  id: string
  title: string
  hazard: string
  camera: string | null
  space: string
  status: string
  created_ts: number
  ack_ts: number | null
  resolved_ts: number | null
}

const cameraClasses: Record<string, DetClass> = { fire: "fire", smoke: "smoke", leak: "water" }

export async function controlRoomLog(signal: AbortSignal): Promise<{ entries: LogEntry[]; state: string }> {
  const response = await fetch("/api/control-room/summary", { signal, cache: "no-store" })
  if (!response.ok) throw new Error("Control-room history unavailable")
  const { alerts, state }: { alerts: MonitorAlert[]; state: string } = await response.json()
  const entries = alerts.map((a): LogEntry => ({
    id: "control-room/" + a.id,
    title: a.title,
    detail: ["Control room", a.space, a.status].join(" · "),
    cls: a.status === "resolved" ? "cleared" : cameraClasses[a.hazard] ?? "monitor",
    camera: a.camera ?? a.space,
    time: new Date((a.resolved_ts ?? a.ack_ts ?? a.created_ts) * 1000),
  }))
  return { entries, state }
}
