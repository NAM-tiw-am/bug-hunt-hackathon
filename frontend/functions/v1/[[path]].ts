// Cloudflare Pages Function: proxy /v1/* to the backend API.
// Set the BACKEND_ORIGIN environment variable in the Pages project
// (e.g. https://cape-watches-almost-cleanup.trycloudflare.com or your
// permanent https://api.echflow.in). Same-origin from the browser's view,
// so the refresh cookie stays first-party and CSRF Origin checks pass.
export const onRequest: PagesFunction = async (context) => {
  const origin = context.env.BACKEND_ORIGIN
  if (!origin) {
    return new Response(JSON.stringify({ error: { code: 'CONFIG', message: 'BACKEND_ORIGIN is not set.' } }), {
      status: 500,
      headers: { 'content-type': 'application/json' },
    })
  }
  const url = new URL(context.request.url)
  const target = origin.replace(/\/$/, '') + url.pathname + url.search
  const req = new Request(target, context.request)
  // Host header must match the backend, not the Pages domain.
  req.headers.set('Host', new URL(origin).host)
  return fetch(req)
}
