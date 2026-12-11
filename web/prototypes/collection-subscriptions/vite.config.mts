import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin, type ViteDevServer } from 'vite'

const here = fileURLToPath(new URL('.', import.meta.url))
const web = fileURLToPath(new URL('../../', import.meta.url))

function watchlistFixture(): Plugin {
  let rows = [{
    id: 'sample-author', platform: 'douyin', kind: 'author', target_id: 'MS4wLjABAAAA-demo',
    label: '测试', enabled: false, interval_seconds: 21600, pages: 1,
    next_run_at: new Date().toISOString(), last_run_at: null, last_error: null,
    consecutive_failures: 0, runs: 0,
  }]
  const route = '/api/v1/admin/watchlist'

  function registerFixture(server: Pick<ViteDevServer, 'middlewares'>) {
    server.middlewares.use(async (request, response, next) => {
      const path = request.url?.split('?')[0] ?? ''
      if (!path.startsWith('/api/')) return next()
      const respond = (data: unknown, status = 200) => {
        response.statusCode = status
        response.setHeader('Content-Type', 'application/json; charset=utf-8')
        response.end(JSON.stringify({ success: status < 400, data, error: status >= 400 ? { code: 'NOT_FOUND', message: '此接口仅在完整 DTK 控制台可用' } : null }))
      }
      if (path === '/api/v1/auth/me') return respond({ user: { id: 'demo', username: '本地原型', role: 'admin' } })
      if (path === route && request.method === 'GET') {
        return respond({ items: rows, total: rows.length, enabled: true, min_interval_seconds: 900, default_interval_seconds: 21600,
          stats: { entries: rows.length, enabled: rows.filter(row => row.enabled).length, failing: 0, runs: 0 } })
      }
      if (path === `${route}/pause`) {
        rows = rows.map(row => ({ ...row, enabled: false }))
        return respond({ paused: rows.length })
      }
      if (path === route || path.startsWith(`${route}/`)) {
        const id = path.slice(route.length + 1)
        const found = rows.find(row => row.id === id)
        if (request.method === 'DELETE' && found) {
          rows = rows.filter(row => row.id !== id)
          return respond({ removed: true })
        }
        if (request.method === 'POST' || (request.method === 'PATCH' && found)) {
          let body = ''
          for await (const chunk of request) body += String(chunk)
          let patch: Record<string, unknown>
          try {
            patch = JSON.parse(body || '{}')
          } catch {
            return respond(null, 400)
          }
          if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return respond(null, 400)
          if (found) {
            Object.assign(found, patch)
            return respond(found)
          }
          const row = { id: crypto.randomUUID(), enabled: true, pages: 1,
            next_run_at: new Date().toISOString(), last_run_at: null, last_error: null,
            consecutive_failures: 0, runs: 0, ...patch }
          rows = [...rows, row]
          return respond(row, 201)
        }
      }
      return respond(null, 404)
    })
  }

  return {
    name: 'watchlist-local-fixture',
    configureServer: registerFixture,
    configurePreviewServer: registerFixture,
  }
}

export default defineConfig({
  root: here,
  publicDir: `${web}public`,
  resolve: { alias: { '@': `${web}src` } },
  define: { 'import.meta.env.VITE_API_BASE_URL': '""' },
  plugins: [react(), watchlistFixture()],
  server: {
    host: '127.0.0.1', port: 4178, strictPort: true, fs: { allow: [web] },
    watch: { usePolling: true },
  },
})
