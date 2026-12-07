import { motion, AnimatePresence } from "motion/react"
import { Button } from "@/components/ui/button"
import { mmss, useElapsed } from "@/components/panels"
import { acknowledge, resolveAll } from "@/lib/engine"
import { LABELS } from "@/lib/types"
import { useTwin } from "@/store"

/** Red band across the top of every view while any camera alarm is open. It only goes away on Resolve. */
export function AlarmBand() {
  const incidents = useTwin((s) => s.incidents)
  const cameras = useTwin((s) => s.cameras)
  const setView = useTwin((s) => s.setView)
  const select = useTwin((s) => s.select)
  const lead = incidents[0]
  const first = incidents.at(-1)
  const elapsed = useElapsed(first)
  const cam = cameras.find((c) => c.id === lead?.camera)
  const unacked = incidents.some((i) => !i.acked)
  return (
    <AnimatePresence>
      {lead && cam && (
        <motion.div role="alert" initial={{ y: -48, opacity: 0 }} animate={{ y: 0, opacity: 1 }} exit={{ y: -48, opacity: 0 }}
          transition={{ type: "spring", bounce: 0.1, duration: 0.3 }}
          className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 bg-destructive px-4 py-2.5 text-white">
          <div className="flex min-w-0 items-center gap-3">
            {unacked && <span className="relative flex size-3"><span className="absolute inline-flex size-full animate-ping rounded-full bg-white opacity-75" /><span className="relative inline-flex size-3 rounded-full bg-white" /></span>}
            <span className="font-semibold">{LABELS[lead.cls]} in the {cam.space.toLowerCase()}</span>
            <span className="text-white/80">{cam.name}{incidents.length > 1 ? `, and ${incidents.length - 1} more` : ""}</span>
            <span className="font-mono tabular-nums">{elapsed == null ? "" : `${mmss(elapsed)} since first sign`}</span>
          </div>
          <div className="flex gap-2">
            <Button size="sm" variant="secondary" onClick={() => { setView("cameras"); select(cam.id) }}>Show camera</Button>
            {unacked
              ? <Button size="sm" className="bg-white text-destructive hover:bg-white/90" onClick={acknowledge}>Acknowledge</Button>
              : <Button size="sm" className="bg-white text-destructive hover:bg-white/90" onClick={resolveAll}>Mark resolved</Button>}
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
