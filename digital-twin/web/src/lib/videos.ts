/** One <video> per source file, shared by every tile that shows it (CAM 1 and CAM 2 crop the same recording). */
const pool = new Map<string, HTMLVideoElement>()

export function videoFor(url: string): HTMLVideoElement {
  let v = pool.get(url)
  if (!v) {
    v = document.createElement("video")
    v.src = url
    v.muted = true
    v.loop = true
    v.playsInline = true
    v.preload = "auto"
    pool.set(url, v)
    void v.play().catch(() => { /* autoplay blocked until the first click */ })
  }
  return v
}

export function playAll() {
  pool.forEach((v) => void v.play().catch(() => {}))
}

export function restart(url: string) {
  const v = videoFor(url)
  v.currentTime = 0
  void v.play().catch(() => {})
}
