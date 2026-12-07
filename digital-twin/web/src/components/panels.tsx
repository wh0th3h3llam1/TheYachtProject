import NumberFlow from "@number-flow/react"
import { useEffect, useState } from "react"
import { AnimatePresence } from "motion/react"
import { AnimatedListItem } from "@/components/ui/animated-list"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import AnimatedStepper from "@/components/smoothui/animated-stepper"
import { BOX_COLOR, LABELS, type Incident } from "@/lib/types"
import { videoFor } from "@/lib/videos"
import { useTwin } from "@/store"

/** Seconds since the first sign on camera, for the incident that leads. */
export function useElapsed(i: Incident | undefined): number | null {
  const cameras = useTwin((s) => s.cameras)
  const [now, setNow] = useState(0)
  useEffect(() => {
    if (!i) return
    const id = window.setInterval(() => setNow(performance.now()), 100)
    return () => window.clearInterval(id)
  }, [i])
  if (!i) return null
  const cam = cameras.find((c) => c.id === i.camera)
  if (i.firstVideoT != null && cam?.url) {
    const t = videoFor(cam.url).currentTime
    if (t >= i.firstVideoT) return t - i.firstVideoT
  }
  return Math.max(0, (now - i.startedAt) / 1000 + (i.confirmedVideoT != null && i.firstVideoT != null ? i.confirmedVideoT - i.firstVideoT : 0))
}

export const mmss = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${(s % 60).toFixed(1).padStart(4, "0")}`

export function StatStrip() {
  const today = useTwin((s) => s.detectionsToday)
  const lead = useTwin((s) => s.incidents[0])
  const tracks = useTwin((s) => s.tracks)
  const ttd = lead?.confirmedVideoT != null && lead.firstVideoT != null ? lead.confirmedVideoT - lead.firstVideoT : null
  const ms = Object.values(tracks).find((t) => t?.inference_ms?.mean)?.inference_ms?.mean ?? null
  const model = Object.values(tracks).find((t) => t?.model)?.model ?? null
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Stat label="Detections today"><NumberFlow value={today} /></Stat>
      <Stat label="Time to detect">{ttd == null ? <span className="text-muted-foreground">none yet</span> : <><NumberFlow value={ttd} format={{ minimumFractionDigits: 1, maximumFractionDigits: 1 }} /><span className="ml-1 text-sm text-muted-foreground">s</span></>}</Stat>
      <Stat label="Detector">{model ? <span className="text-base">{model}</span> : <span className="text-base">YOLO11n <span className="text-muted-foreground">(not trained yet)</span></span>}</Stat>
      <Stat label="Inference">{ms == null ? <span className="text-muted-foreground">no run yet</span> : <><NumberFlow value={ms} /><span className="ml-1 text-sm text-muted-foreground">ms / frame</span></>}</Stat>
    </div>
  )
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <Card className="gap-1 py-3">
      <CardContent className="px-4">
        <div className="text-xs text-muted-foreground">{label}</div>
        <div className="mt-1 font-mono text-2xl font-semibold tracking-tight tabular-nums">{children}</div>
      </CardContent>
    </Card>
  )
}

export function ResponseClock() {
  const lead = useTwin((s) => s.incidents.at(-1)) // the first incident is the one the clock counts from
  const cameras = useTwin((s) => s.cameras)
  const tracks = useTwin((s) => s.tracks)
  const elapsed = useElapsed(lead)
  const conf = lead ? tracks[lead.camera]?.confirmed : undefined
  const cam = cameras.find((c) => c.id === lead?.camera)
  const smoke = tracks.cam2?.confirmed.find((c) => c.cls === "smoke")
  return (
    <Card>
      <CardHeader>
        <CardTitle>Response clock</CardTitle>
        <CardDescription>Since the first sign on camera</CardDescription>
        <Badge variant={lead ? "destructive" : "outline"} className="col-start-2 row-span-2 row-start-1 self-start justify-self-end">{lead ? "Running" : "Standby"}</Badge>
      </CardHeader>
      <CardContent>
        <div className="font-mono text-4xl font-semibold tracking-tight tabular-nums">{elapsed == null ? "00:00.0" : mmss(elapsed)}</div>
        <dl className="mt-4 grid grid-cols-[1fr_auto] gap-x-3 gap-y-1.5 text-sm">
          <dt className="text-muted-foreground">First sign on camera</dt><dd className="font-mono">{lead?.firstVideoT != null ? `${lead.firstVideoT.toFixed(1)} s into ${cam?.name}` : "none"}</dd>
          <dt className="text-muted-foreground">Twin confirmed it</dt><dd className="font-mono">{lead?.confirmedVideoT != null && lead.firstVideoT != null ? `+${(lead.confirmedVideoT - lead.firstVideoT).toFixed(1)} s` : lead ? "now" : "none"}</dd>
          <dt className="text-muted-foreground">Room lost to smoke</dt><dd className="font-mono">{lead && smoke && conf ? `+${(smoke.first_t - (lead.firstVideoT ?? 0)).toFixed(0)} s` : "none"}</dd>
          <dt className="text-muted-foreground">Crew action</dt><dd className="text-muted-foreground">from the incident report</dd>
        </dl>
      </CardContent>
    </Card>
  )
}

const STEPS = [
  { label: "Look at the camera", description: "Confirm what the twin saw" },
  { label: "Trip the fuel quick-closing valves", description: "Stop fuel to the engine room" },
  { label: "Stop fans, shut fire dampers", description: "Cut the air supply" },
  { label: "Muster and count heads", description: "Clear the space before CO₂" },
  { label: "Release fixed CO₂", description: "On the master's order" },
]

export function ResponseSteps() {
  const lead = useTwin((s) => s.incidents[0])
  const [step, setStep] = useState(0)
  useEffect(() => { setStep(lead ? (lead.acked ? 1 : 0) : 0) }, [lead?.key, lead?.acked, lead])
  return (
    <Card>
      <CardHeader>
        <CardTitle>What to do now</CardTitle>
        <CardDescription>The twin advises; the crew acts. Click a step when it's done.</CardDescription>
      </CardHeader>
      <CardContent>
        <AnimatedStepper steps={STEPS} variant="vertical" currentStep={step} onStepChange={setStep} allowClickNavigation />
      </CardContent>
    </Card>
  )
}

export function EventsCard() {
  const log = useTwin((s) => s.log)
  return (
    <Card>
      <CardHeader><CardTitle>Events</CardTitle></CardHeader>
      <CardContent className="max-h-80 overflow-auto">
        {log.length === 0 ? <p className="text-sm text-muted-foreground">No events yet. Press Play incident, or simulate one.</p> : (
          <div className="flex flex-col gap-2"><AnimatePresence initial={false}>
            {log.map((e) => (
              <AnimatedListItem key={e.id}><div className="grid grid-cols-[8px_1fr_auto] items-start gap-3 rounded-lg border bg-muted/40 p-3">
                <span className="mt-1.5 size-2 rounded-full" style={{ background: (e.cls === "cleared" || e.cls === "monitor") ? "var(--color-muted-foreground)" : BOX_COLOR[e.cls] }} />
                <div className="min-w-0"><div className="text-sm font-medium">{e.title}</div><div className="text-xs text-muted-foreground">{e.detail}</div></div>
                <time className="font-mono text-[11px] text-muted-foreground">{e.time.toLocaleTimeString([], { hour12: false })}</time>
              </div></AnimatedListItem>
            ))}
          </AnimatePresence></div>
        )}
      </CardContent>
    </Card>
  )
}

export { LABELS }
