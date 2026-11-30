import { useEffect, useRef } from "react"
import { boxesAt } from "@/lib/engine"
import { BOX_COLOR, type Camera } from "@/lib/types"
import { videoFor } from "@/lib/videos"
import { cn } from "@/lib/utils"
import { useTwin } from "@/store"

/** Draws one camera: its part of the source video, then the detection boxes on top. */
export function CameraFeed({ camera, className, hud = true, onClick }: {
  camera: Camera; className?: string; hud?: boolean; onClick?: () => void
}) {
  const ref = useRef<HTMLCanvasElement>(null)
  const track = useTwin((s) => s.tracks[camera.id])
  const sim = useTwin((s) => s.simulated[camera.id])
  const hot = useTwin((s) => s.incidents.some((i) => i.camera === camera.id))
  const countRef = useRef<HTMLSpanElement>(null)

  useEffect(() => {
    const cv = ref.current
    if (!cv || !camera.url) return
    const v = videoFor(camera.url)
    const poster = new Image()
    if (camera.poster_url) poster.src = camera.poster_url
    let raf = 0
    const draw = () => {
      const c = cv.getContext("2d")!
      const r = cv.getBoundingClientRect()
      const W = Math.max(1, Math.round(r.width * devicePixelRatio)), H = Math.max(1, Math.round(r.height * devicePixelRatio))
      if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H }
      const [x, y, w, h] = camera.crop
      const src: CanvasImageSource | null = v.readyState >= 2 ? v : poster.complete && poster.naturalWidth ? poster : null
      c.save()
      if (camera.mirror) { c.translate(W, 0); c.scale(-1, 1) }
      if (src) {
        const sw = v.readyState >= 2 ? v.videoWidth : poster.naturalWidth, sh = v.readyState >= 2 ? v.videoHeight : poster.naturalHeight
        c.drawImage(src, x * sw, y * sh, w * sw, h * sh, 0, 0, W, H)
      } else { c.fillStyle = "#0a0a0a"; c.fillRect(0, 0, W, H) }
      c.restore()
      const t = v.currentTime
      const boxes = [...boxesAt(track, t), ...(sim ? [sim] : [])]
      const s = W / 1280
      for (const b of boxes) {
        const col = BOX_COLOR[b.cls], [bx, by, bw, bh] = b.box
        const X = bx * W + 2, Y = by * H + 2, BW = bw * W - 4, BH = bh * H - 4
        c.globalAlpha = 0.14; c.fillStyle = col; c.fillRect(X, Y, BW, BH); c.globalAlpha = 1
        c.lineWidth = Math.max(2, 5 * s); c.strokeStyle = col; c.strokeRect(X, Y, BW, BH)
        const fs = Math.max(11, 24 * s), label = `${b.cls.replace("_", " ")} ${b.conf.toFixed(2)}`
        c.font = `600 ${fs}px "Geist Mono", ui-monospace, monospace`
        const tw = c.measureText(label).width + fs * 0.8, ly = Y < fs + 10 ? Y : Y - fs - 10
        c.fillStyle = col; c.fillRect(X, ly, tw, fs + 10)
        c.fillStyle = "#0a0a0a"; c.fillText(label, X + fs * 0.4, ly + fs + 1)
      }
      if (countRef.current) countRef.current.textContent = boxes.length ? `${boxes.length} detection${boxes.length > 1 ? "s" : ""}` : ""
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [camera, track, sim])

  return (
    <div
      className={cn("relative aspect-video w-full overflow-hidden rounded-lg bg-black", hot && "ring-4 ring-destructive", onClick && "cursor-pointer", className)}
      onClick={onClick}
      role={onClick ? "button" : undefined}
      tabIndex={onClick ? 0 : undefined}
      onKeyDown={onClick ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onClick() } } : undefined}
      aria-label={`${camera.name}, ${camera.space}`}
    >
      <canvas ref={ref} className="absolute inset-0 size-full" />
      {hud && (
        <div className="pointer-events-none absolute inset-0 font-mono text-[11px] text-white [text-shadow:0_1px_2px_#000]">
          <div className="absolute bottom-2 left-2.5 flex items-center gap-2">
            <span className="rounded bg-destructive px-1.5 font-semibold [text-shadow:none]">LIVE</span>
            <span>{camera.name}</span><span className="opacity-80">{camera.space}</span>
          </div>
          <span ref={countRef} className="absolute right-2.5 bottom-2" />
          {camera.stand_in && <span className="absolute top-2 right-2.5 rounded bg-black/50 px-1.5 opacity-80">stand-in footage</span>}
        </div>
      )}
    </div>
  )
}
