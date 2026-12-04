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
export const onRequest: PagesFunction = async (context) => {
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
  if (!url.pathname.startsWith('/v1/')) {
    return fail(400, 'BAD_REQUEST', 'this proxy forwards /v1/ paths only')
  }

  const req = new Request(origin.replace(/\/$/, '') + url.pathname + url.search, context.request)
  try {
    return await fetch(req)
  } catch (err) {
    return fail(502, 'BAD_GATEWAY', `backend unreachable at ${originUrl.host}: ${err instanceof Error ? err.message : String(err)}`)
  }
}
