import { useEffect, useState } from "react"
import { Badge } from "@/components/ui/badge"
import { BorderBeam } from "@/components/ui/border-beam"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { CameraFeed } from "@/components/camera-feed"
import { EventsCard, ResponseClock, ResponseSteps, StatStrip } from "@/components/panels"
import { simulate, unlockAudio } from "@/lib/engine"
import { BOX_COLOR, LABELS, type DetClass } from "@/lib/types"
import { playAll, restart, videoFor } from "@/lib/videos"
import { cn } from "@/lib/utils"
import { useTwin } from "@/store"

const SIMS: DetClass[] = ["fire", "smoke", "sparks", "water", "alarm_beacon"]

export function CamerasView() {
  const cameras = useTwin((s) => s.cameras)
  const layout = useTwin((s) => s.layout)
  const selected = useTwin((s) => s.selected)
  const select = useTwin((s) => s.select)
  const incidents = useTwin((s) => s.incidents)
  const cam = cameras.find((c) => c.id === selected) ?? cameras[0]
  const hotIds = new Set(incidents.map((i) => i.camera))
  // in the grid the alarming cameras come first, and the newest one spans the full width
  const lead = incidents[0]?.camera
  const rank = (id: string) => (id === lead ? 2 : hotIds.has(id) ? 1 : 0)
  const ordered = [...cameras].sort((a, b) => rank(b.id) - rank(a.id))
  if (!cam) return null
  return (
    <div className="grid gap-4 p-4 xl:grid-cols-[minmax(0,1fr)_360px]">
      <div className="xl:col-span-2"><StatStrip /></div>
      <div className="flex min-w-0 flex-col gap-4">
        <Card className={cn("relative overflow-hidden", hotIds.size > 0 && "ring-1 ring-destructive")}>
          <CardHeader>
            <CardTitle>{layout === "single" ? `${cam.space}, ${cam.name}` : "All cameras"}</CardTitle>
            <CardDescription>{layout === "single" ? cam.credit : "Every camera, live. Alarming cameras move to the front."}</CardDescription>
          </CardHeader>
          <CardContent>
            {layout === "single" ? <CameraFeed camera={cam} /> : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {ordered.map((c) => (
                  <CameraFeed key={c.id} camera={c} onClick={() => select(c.id)}
                    className={cn(c.id === lead && "sm:col-span-2", c.id === selected && !hotIds.has(c.id) && "ring-2 ring-primary")} />
                ))}
              </div>
            )}
            <Timeline url={cameras[0]?.url ?? null} />
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Button onClick={() => { unlockAudio(); cameras[0]?.url && restart(cameras[0].url); playAll() }}>Play incident</Button>
              <span className="mx-1 text-xs text-muted-foreground">Simulate on {cam.name}:</span>
              {SIMS.map((k) => (
                <Button key={k} size="sm" variant="outline" onClick={() => { unlockAudio(); simulate(k) }}>
                  <span className="size-2 rounded-full" style={{ background: BOX_COLOR[k] }} />{k === "alarm_beacon" ? "Alarm beacon" : LABELS[k].split(" ")[0]}
                </Button>
              ))}
            </div>
          </CardContent>
          {hotIds.size > 0 && <BorderBeam size={260} duration={3} colorFrom="#ef4444" colorTo="#fca5a5" />}
        </Card>
      </div>
      <aside className="flex min-w-0 flex-col gap-4">
        <ResponseClock />
        <ResponseSteps />
        <EventsCard />
      </aside>
    </div>
  )
}

/** Scrub bar for the incident recording, with the confirmed detections marked on it. */
function Timeline({ url }: { url: string | null }) {
  const tracks = useTwin((s) => s.tracks)
  const [t, setT] = useState(0)
  const [d, setD] = useState(1)
  useEffect(() => {
    if (!url) return
    const v = videoFor(url)
    const id = window.setInterval(() => { setT(v.currentTime); setD(v.duration || 1) }, 200)
    return () => window.clearInterval(id)
  }, [url])
  if (!url) return null
  const marks = Object.values(tracks).flatMap((tr) => tr?.confirmed ?? [])
  return (
    <button type="button" aria-label="Seek the recording" className="relative mt-3 block h-7 w-full overflow-hidden rounded-md bg-muted"
      onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); videoFor(url).currentTime = ((e.clientX - r.left) / r.width) * d }}>
      <span className="absolute inset-y-0 left-0 bg-foreground/10" style={{ width: `${(t / d) * 100}%` }} />
      {marks.map((m, i) => (
        <span key={i} title={`${LABELS[m.cls]} confirmed at ${m.t.toFixed(1)} s`} className="absolute inset-y-1 w-1 rounded-sm" style={{ left: `${(m.t / d) * 100}%`, background: BOX_COLOR[m.cls] }} />
      ))}
      <span className="absolute inset-y-0 w-0.5 bg-foreground" style={{ left: `${(t / d) * 100}%` }} />
      <span className="absolute top-1/2 right-2 -translate-y-1/2 font-mono text-[11px] text-muted-foreground">{t.toFixed(1)} s</span>
    </button>
  )
}

/** The Bridge is the existing dashboard, untouched, plus a small camera window. */
export function BridgeView() {
  const cameras = useTwin((s) => s.cameras)
  const incidents = useTwin((s) => s.incidents)
  const setView = useTwin((s) => s.setView)
  const [i, setI] = useState(0)
  useEffect(() => {
    const id = window.setInterval(() => setI((x) => x + 1), 8000)
    return () => window.clearInterval(id)
  }, [])
  const pip = cameras.find((c) => c.id === incidents[0]?.camera) ?? cameras[i % Math.max(1, cameras.length)]
  return (
    <div className="relative h-full min-h-[calc(100svh-3.5rem)]">
      <iframe title="Bridge" src="/twin/" className="absolute inset-0 size-full border-0" />
      {pip && (
        <div className="absolute bottom-4 left-4 w-[min(360px,calc(100%-2rem))] overflow-hidden rounded-xl border bg-card shadow-2xl">
          <CameraFeed camera={pip} onClick={() => setView("cameras")} className="rounded-none" />
          <div className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
            <span className="text-muted-foreground">{incidents.length ? "Alarm camera" : "Cycling cameras every 8 s"}</span>
            {incidents.length > 0 && <Badge variant="destructive">{LABELS[incidents[0].cls]}</Badge>}
          </div>
        </div>
      )}
    </div>
  )
}
