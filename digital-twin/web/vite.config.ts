import fs from 'node:fs'
import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The app is served by the twin API at /app/. In dev, /api and /media go to the API on :8000,
// and the existing Bridge dashboard is reached at /twin/.
export default defineConfig({
  base: '/app/',
  plugins: [react(), tailwindcss(), serveDir('/media', '../media'), serveDir('/twin', '../twin')],
  resolve: { alias: { '@': path.resolve(import.meta.dirname, './src') } },
  server: {
    proxy: {
      '/api': { target: 'http://localhost:8000', ws: true },
    },
  },
})
/** Dev only: serve ../media and the existing ../twin dashboard so the app runs without the API. */
function serveDir(mount: string, dir: string) {
  const root = path.resolve(import.meta.dirname, dir)
  return {
    name: `serve-${mount.slice(1)}`,
    configureServer(server: import('vite').ViteDevServer) {
      server.middlewares.use(mount, (req, res, next) => {
        let file = path.join(root, decodeURIComponent((req.url ?? '/').split('?')[0]))
        if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html')
        if (!file.startsWith(root) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) return next()
        const type = file.endsWith('.mp4') ? 'video/mp4' : file.endsWith('.json') ? 'application/json' : file.endsWith('.jpg') ? 'image/jpeg' : file.endsWith('.html') ? 'text/html' : file.endsWith('.png') ? 'image/png' : 'application/octet-stream'
        const size = fs.statSync(file).size
        const range = req.headers.range?.match(/bytes=(\d*)-(\d*)/)
        if (range) {
          const start = Number(range[1] || 0), end = range[2] ? Number(range[2]) : size - 1
          res.writeHead(206, { 'Content-Type': type, 'Content-Range': `bytes ${start}-${end}/${size}`, 'Accept-Ranges': 'bytes', 'Content-Length': end - start + 1 })
          fs.createReadStream(file, { start, end }).pipe(res)
        } else {
          res.writeHead(200, { 'Content-Type': type, 'Content-Length': size, 'Accept-Ranges': 'bytes' })
          fs.createReadStream(file).pipe(res)
        }
      })
    },
  }
}