// Cloudflare Pages Function: proxy /v1/* to the backend API.
// Set the BACKEND_ORIGIN environment variable in the Pages project
// (e.g. https://<your-tunnel>.trycloudflare.com or your permanent
// https://api.example.com). Same-origin from the browser's view, so the
// refresh cookie stays first-party and CSRF Origin checks pass.
//
// Security notes (review-audit round 1 hardening):
// - The proxy is /v1-ONLY: the URL constructor normalizes dot segments, so
//   checking the NORMALIZED pathname keeps /v1/../readyz from escaping to
//   non-/v1 backend paths.
// - BACKEND_ORIGIN is validated (http/https scheme, parseable URL); a
//   malformed value fails with a structured 500 instead of an opaque
//   exception.
// - fetch failures (dead tunnel, DNS, timeouts) return a structured 502
//   instead of an unhandled exception.
//
// Security notes (stack review P2, PR #127):
// - STAFF-ROUTE BLOCKLIST (below): the PARTICIPANT portal's proxy never
//   forwards staff-owned route families, regardless of backend deployment
//   shape. Pre-split, the combined backend still mounts the review/admin/
//   ops/testing routers plus staff auth/execution routes under /v1 (see the
//   include_router list in backend/app/main.py); post-split (REM-002 /
//   PR #128) those families move to the staff process - and even then the
//   participant proxy has no business forwarding them. The blocklist is
//   defense in depth, NOT a substitute for the split: it must not be read
//   as permission to point BACKEND_ORIGIN at the combined backend.
// - Every path check runs against the PERCENT-DECODED pathname: the backend
//   (uvicorn unquotes the raw path before Starlette matches routes), so a
//   startsWith on the encoded pathname is bypassable (/v1/%61dmin/...
//   decodes to /v1/admin/... at the backend). Undecodable sequences fail
//   CLOSED with the blocklist's neutral 404 rather than being forwarded.
// - The checks also run against the dot-segment-normalized decoded path, so
//   a hop between proxy and backend that unquotes %2E%2E and normalizes
//   cannot walk into a staff family from a /v1/ path.

// Pages project environment. BACKEND_ORIGIN is optional on purpose: an
// unset value must surface as the structured 500 below, not as a type hole
// that pretends every deployment sets it.
interface Env {
  BACKEND_ORIGIN?: string
}

// STAFF-ROUTE BLOCKLIST (stack review P2, PR #127). Path-segment prefixes:
// an entry matches the exact path or a sub-path below it - '/v1/admin/'
// covers '/v1/admin' and '/v1/admin/events'; '/v1/auth/register' does NOT
// cover '/v1/auth/registration'. Keep every entry documented with its
// owning router so the list stays auditable against the mount list in
// backend/app/main.py; when the split (PR #128 / REM-002) moves a family to
// the staff process, the entry STAYS (defense in depth), it does not move.
const STAFF_ROUTE_PREFIXES: readonly string[] = [
  // admin.py (every route: /admin/events|stages|jobs|users|challenges|
  // disputes|adjustments|system|sessions|ops|audit/*), admin_levels.py
  // (/admin/teams/{id}/repo-lock, /admin/events/{id}/repo-options|progress|
  // levels/bootstrap, /admin/jobs/auto-submit), admin_malpractice.py
  // (/admin/malpractice/*, /admin/events/{id}/incidents, /admin/incidents/*),
  // workspace.py (/admin/workspaces*), execution.py (/admin/execution/*).
  // NOTE: participant malpractice telemetry is POST /v1/malpractice/events
  // (admin_malpractice.py ingest, participant-only) and stays forwarded.
  '/v1/admin/',
  // review.py: /review/queue, /review/items/{id}(/claim|release|decision) -
  // the reviewer/organizer/admin family behind the DEC-6 role matrix.
  '/v1/review/',
  // Staff ops family (flag read surface; REM-036 types it in
  // frontend/src/lib/types.ts). No backend route on this branch yet - it
  // arrives with the split - so pre-blocking it is harmless and keeps the
  // participant proxy from regressing when it lands.
  '/v1/ops/',
  // Staff/test-harness family: execution.py (/testing/official-jobs,
  // /testing/queue-state) and workspace.py fault-injection probes
  // (/testing/faults, /testing/health, /testing/append-counts, ...) - all
  // behind require_organizer plus the allow_fault_injection double gate.
  '/v1/testing/',
  // execution.py: POST /execution/jobs/{job_id}/cancel - organizer
  // execution control (require_organizer). Participant cancellation is
  // /v1/execution/practice/{job_id}/cancel and must stay forwarded.
  '/v1/execution/jobs/',
  // execution.py: POST /execution/submissions/{submission_id}/
  // official-run-signature - the step_up_verified (organizer|admin) release
  // signature; the ONLY route in this family, so the whole family is staff.
  // Participant submissions live under /v1/submissions (submissions.py).
  '/v1/execution/submissions/',
  // auth.py: POST /auth/register - admin-only STAFF registration
  // (require_admin + step_up_verified; roles reviewer|organizer|admin).
  // Participants do not self-register: participant accounts are created by
  // admins via POST /v1/admin/events/{event_id}/participants (blocked by
  // the /v1/admin/ entry above), so this entry stays.
  '/v1/auth/register',
  // auth.py: POST /auth/step-up - staff-console elevation (AUTH-09). The
  // only caller in this tree is frontend/src/components/StepUp.tsx, imported
  // solely by src/pages/admin/*. REM-003: step-up's production home is a
  // separate admin origin behind Cloudflare Access - never the public
  // participant proxy.
  '/v1/auth/step-up',
]

// Path-segment prefix match for one blocklist entry: strip the optional
// trailing slash, then compare against the exact path and the sub-path
// boundary - never against a sibling that merely shares leading characters.
function matchesStaffPrefix(pathname: string, entry: string): boolean {
  const family = entry.endsWith('/') ? entry.slice(0, -1) : entry
  return pathname === family || pathname.startsWith(family + '/')
}

function isStaffRoute(pathname: string): boolean {
  return STAFF_ROUTE_PREFIXES.some((entry) => matchesStaffPrefix(pathname, entry))
}

// RFC 3986 remove_dot_segments over an already-decoded path. Pure string
// work - no URL re-parse - so '?'/'#' decoded inside a segment stay part of
// the path, exactly what the backend would see (and cannot route to any
// template). '..' above the root is ignored, like the URL parser does.
function normalizeDotSegments(pathname: string): string {
  const out: string[] = []
  for (const segment of pathname.split('/')) {
    if (segment === '.') continue
    if (segment === '..') {
      if (out.length > 1) out.pop()
      continue
    }
    out.push(segment)
  }
  return out.join('/')
}

export const onRequest: PagesFunction<Env> = async (context) => {
  const fail = (status: number, code: string, message: string) =>
    new Response(JSON.stringify({ error: { code, message } }), {
      status,
      headers: { 'content-type': 'application/json' },
    })

  const origin = context.env.BACKEND_ORIGIN
  if (!origin) {
    return fail(500, 'CONFIG', 'BACKEND_ORIGIN is not set.')
  }
  let originUrl: URL
  try {
    originUrl = new URL(origin)
  } catch {
    return fail(500, 'CONFIG', `BACKEND_ORIGIN is not a valid URL: ${JSON.stringify(String(origin))}`)
  }
  if (originUrl.protocol !== 'https:' && originUrl.protocol !== 'http:') {
    return fail(500, 'CONFIG', `BACKEND_ORIGIN must be an http(s) URL, saw ${originUrl.protocol}`)
  }

  // new URL(...) normalizes dot segments: /v1/../readyz arrives here as
  // /readyz, which fails the prefix check below - the proxy cannot be
  // escaped off the /v1/ family.
  const url = new URL(context.request.url)

  // The backend routes on the percent-DECODED path (uvicorn unquotes before
  // Starlette matches), so decode first and check every gate on the decoded
  // form: a startsWith on the encoded pathname would forward /v1/%61dmin/...
  // straight into the admin family. decodeURIComponent mirrors that
  // single-pass unquote for every sequence it accepts; sequences it throws
  // on (malformed escapes the backend would leave unroutable) fail CLOSED
  // with the same neutral 404 as the blocklist - no forwarding, no route
  // confirmation.
  let decodedPath: string
  try {
    decodedPath = decodeURIComponent(url.pathname)
  } catch {
    return fail(404, 'NOT_FOUND', 'not found')
  }
  // Both the decoded path and its dot-segment-normalized form must clear
  // every gate: the normalized form closes the %2E%2E traversal window for
  // any intermediate hop that decodes-then-normalizes before routing.
  const pathForms = [decodedPath, normalizeDotSegments(decodedPath)]

  if (pathForms.some((p) => !p.startsWith('/v1/'))) {
    return fail(400, 'BAD_REQUEST', 'this proxy forwards /v1/ paths only')
  }
  if (pathForms.some((p) => isStaffRoute(p))) {
    // Neutral 404 on purpose: never confirm the route exists. Staff
    // families belong on the staff origin (REM-002 split), not behind the
    // public participant proxy - see the blocklist header above.
    return fail(404, 'NOT_FOUND', 'not found')
  }

  const req = new Request(origin.replace(/\/$/, '') + url.pathname + url.search, context.request)
  try {
    return await fetch(req)
  } catch (err) {
    return fail(502, 'BAD_GATEWAY', `backend unreachable at ${originUrl.host}: ${err instanceof Error ? err.message : String(err)}`)
  }
}
