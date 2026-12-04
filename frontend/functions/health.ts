// Cloudflare Pages Function: proxy /health to the backend API so uptime
// probes can watch the public origin end to end.
//
// Review-audit round 1 hardening: BACKEND_ORIGIN is validated (parseable
// http(s) URL) and fetch failures return a structured 502 instead of an
// unhandled exception - a probe must never crash the Function.
export const onRequest: PagesFunction = async (context) => {
  const origin = context.env.BACKEND_ORIGIN
  if (!origin) {
    return new Response(JSON.stringify({ status: 'error', reason: 'BACKEND_ORIGIN not set' }), {
      status: 500,
      headers: { 'content-type': 'application/json' },
    })
  }
  let originUrl: URL
  try {
    originUrl = new URL(origin)
  } catch {
    return new Response(JSON.stringify({ status: 'error', reason: `BACKEND_ORIGIN is not a valid URL: ${JSON.stringify(String(origin))}` }), {
      status: 500,
      headers: { 'content-type': 'application/json' },
    })
  }
  if (originUrl.protocol !== 'https:' && originUrl.protocol !== 'http:') {
    return new Response(JSON.stringify({ status: 'error', reason: `BACKEND_ORIGIN must be an http(s) URL, saw ${originUrl.protocol}` }), {
      status: 500,
      headers: { 'content-type': 'application/json' },
    })
  }
  try {
    return await fetch(origin.replace(/\/$/, '') + '/health')
  } catch (err) {
    return new Response(
      JSON.stringify({ status: 'error', reason: `backend unreachable at ${originUrl.host}: ${err instanceof Error ? err.message : String(err)}` }),
      { status: 502, headers: { 'content-type': 'application/json' } },
    )
  }
}
