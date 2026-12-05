import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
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
export default defineConfig({
  plugins: [react(), tailwindcss()],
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
