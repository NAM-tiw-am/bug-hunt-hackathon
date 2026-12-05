import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// PARTICIPANT build (REM-002 Wave 4, spec §4.8): entry index.html →
// src/main.tsx → src/ParticipantApp.tsx, emitted to dist/participant with
// source maps OFF (the public artifact must not ship staff source paths even
// if the graph were ever polluted — the scan in
// scripts/check_participant_bundle.sh enforces both). The staff build is a
// separate entry/config (vite.config.staff.ts → dist/staff).
//
// Dev (Wave 1 process split, scripts/run_dev.sh): the participant API runs
// on http://127.0.0.1:8100 and the staff/admin API on http://127.0.0.1:8101.
// Staff route families are proxied to :8101 and everything else to :8100 —
// the intentional single-origin REHEARSAL shape: both families are reachable
// through this one dev origin so the refresh cookie stays first-party.
// Production is stricter (RUNBOOK §6.6): the public gateway REJECTS the
// staff families; they are served on the separate admin origin only.
// `npm run dev:staff` (vite.config.staff.ts) instead proxies EVERYTHING to
// the staff API for admin/reviewer work.
const staffProxy = {
  '/v1/admin': { target: 'http://127.0.0.1:8101', changeOrigin: false },
  '/v1/review': { target: 'http://127.0.0.1:8101', changeOrigin: false },
  '/v1/ops': { target: 'http://127.0.0.1:8101', changeOrigin: false },
  '/v1/testing': { target: 'http://127.0.0.1:8101', changeOrigin: false },
  // Staff-only routes OUTSIDE the /v1/admin prefix (W1-R2-a MINOR-1): vite
  // treats a '^'-prefixed key as a regex (http-proxy context matching) and
  // matches it against the FULL request URL INCLUDING the query string, so
  // a bare '$' anchor would silently drop any request carrying ?... (e.g.
  // /v1/auth/register?source=admin) through this table onto the participant
  // upstream — the anchor is therefore (\?|$): end-of-string OR the literal
  // '?' where the query starts (stack review P2 hardening).
  // PR final R3: the §13.3 organizer step-up signature and the admin-only
  // registration moved to the staff app — the gateway contract (RUNBOOK
  // §6.4/§6.6) routes both to the admin origin, so the dev proxy mirrors it.
  '^/v1/execution/jobs/[^/]+/cancel(\\?|$)': { target: 'http://127.0.0.1:8101', changeOrigin: false },
  '^/v1/execution/submissions/[^/]+/official-run-signature(\\?|$)': {
    target: 'http://127.0.0.1:8101',
    changeOrigin: false,
  },
  '^/v1/auth/register(\\?|$)': { target: 'http://127.0.0.1:8101', changeOrigin: false },
}
const participantProxy = {
  '/v1': { target: 'http://127.0.0.1:8100', changeOrigin: false },
  '/health': { target: 'http://127.0.0.1:8100', changeOrigin: false },
}
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    outDir: 'dist/participant',
    // Explicit: the public participant artifact ships NO source maps
    // (spec §4.8; the CI scan fails on any *.map file here).
    sourcemap: false,
  },
  server: {
    port: 5173,
    strictPort: true,
    // Order matters: the more specific staff paths must be matched first.
    proxy: { ...staffProxy, ...participantProxy },
  },
  preview: {
    port: 5173,
    strictPort: true,
    proxy: { ...staffProxy, ...participantProxy },
  },
})
