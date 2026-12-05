import { fileURLToPath, URL } from 'node:url'
import type { ServerResponse } from 'node:http'
import { defineConfig, type Connect, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// STAFF build (REM-002 Wave 4, spec §4.8): entry admin.html →
// src/staff-main.tsx → src/StaffApp.tsx (admin + reviewer surfaces only),
// emitted to dist/staff. This artifact is deployed on the ADMIN ORIGIN
// (behind Cloudflare Access / the admin gateway) — never on the public
// participant origin — so source maps are allowed here (they are forbidden
// in dist/participant; scripts/check_participant_bundle.sh enforces the
// asymmetry).
//
// Dev: `npm run dev:staff` serves this app on port 5174 and proxies ALL /v1
// traffic to the staff/admin API on http://127.0.0.1:8101
// (scripts/run_dev.sh's staff process). Unlike the participant dev server
// there is no route-family split to mirror: the staff origin is staff-only.
const staffProxy = {
  '/v1': { target: 'http://127.0.0.1:8101', changeOrigin: false },
  '/health': { target: 'http://127.0.0.1:8101', changeOrigin: false },
}

// F-01 (control-panel audit): in dev, Vite's built-in SPA fallback serves
// index.html — the PARTICIPANT entry — for every document-shaped request, so
// /, /admin/* and /review/* never reached the staff app and any hard refresh
// of a staff route 404'd. Production mirrors deploy/nginx-staff.conf
// (`try_files $uri $uri/ /admin.html;`), so the dev and preview servers must
// fall back to admin.html the same way.
//
// The middleware below rewrites document-shaped GET/HEAD requests to
// /admin.html before Vite's internal middlewares run: paths without a file
// extension are treated as SPA routes, while assets (anything with an
// extension), Vite internals (/@vite, /@fs, /@id, /node_modules) and the
// proxied API prefixes pass through untouched.
function staffDocumentRewrite(proxyPrefixes: string[]) {
  return (req: Connect.IncomingMessage, _res: ServerResponse, next: Connect.NextFunction): void => {
    const method = (req.method ?? 'GET').toUpperCase()
    if (method !== 'GET' && method !== 'HEAD') return next()
    const raw = req.url ?? '/'
    const path = raw.split('?')[0] ?? raw
    if (path.endsWith('.html')) return next()
    if (/\.[A-Za-z0-9]+$/.test(path)) return next()
    if (path.startsWith('/@') || path.startsWith('/node_modules/')) return next()
    if (proxyPrefixes.some((prefix) => path === prefix || path.startsWith(`${prefix}/`))) return next()
    req.url = `/admin.html${raw.slice(path.length)}`
    return next()
  }
}

function staffHtmlFallback(): Plugin {
  return {
    name: 'staff-html-fallback',
    apply: 'serve',
    configureServer(server) {
      const proxyPrefixes = Object.keys(server.config.server?.proxy ?? {})
      server.middlewares.use(staffDocumentRewrite(proxyPrefixes))
    },
    configurePreviewServer(server) {
      // `vite preview --config vite.config.staff.ts` serves dist/staff, whose
      // only entry is admin.html — same fallback contract as production.
      const proxyPrefixes = Object.keys(server.config.preview?.proxy ?? server.config.server?.proxy ?? {})
      server.middlewares.use(staffDocumentRewrite(proxyPrefixes))
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss(), staffHtmlFallback()],
  build: {
    outDir: 'dist/staff',
    sourcemap: true,
    rollupOptions: {
      // Only the staff entry; index.html (participant) is NEVER built by
      // this config.
      input: fileURLToPath(new URL('./admin.html', import.meta.url)),
    },
  },
  server: {
    port: 5174,
    strictPort: true,
    proxy: staffProxy,
  },
  preview: {
    port: 5174,
    strictPort: true,
    proxy: staffProxy,
  },
})
