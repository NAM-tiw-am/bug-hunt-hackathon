export const onRequest: PagesFunction = async (context) => {
  const origin = context.env.BACKEND_ORIGIN
  if (!origin) {
    return new Response(JSON.stringify({ status: 'error', reason: 'BACKEND_ORIGIN not set' }), {
      status: 500,
      headers: { 'content-type': 'application/json' },
    })
  }
  return fetch(origin.replace(/\/$/, '') + '/health')
}
