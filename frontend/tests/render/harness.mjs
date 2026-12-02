// React render harness for participant-workspace components (TODO section 4:
// "No React-render test harness").
//
// What this adds over the existing node --test suites (which unit-test the
// lib modules through Vite's ssrLoadModule): actual component rendering.
// A component is loaded through the same Vite SSR pipeline, wrapped in the
// providers it needs (react-query QueryClientProvider, react-router
// MemoryRouter), rendered with react-dom/server's renderToString, and the
// output HTML is asserted on. Data-dependent pages get their queries
// prefetched first through the app's own api() module with a mocked global
// fetch, so the tested path is the real wiring: page -> useQuery -> api ->
// fetch -> rendered DOM.
//
// Why renderToString and not a DOM: the repo runs `node --test` with no
// browser or jsdom dependency, and the participant pages render their full
// markup server-side (no effects needed for the states under test). A
// string render is enough to assert the states the TODO names (loading,
// error, empty, populated, banners, buttons); interaction semantics stay
// covered by the lib-level state-machine tests.

import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { renderToString } from 'react-dom/server'
import { createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

/**
 * One Vite SSR server shared per test file (start/stop once), matching the
 * withModule pattern of the existing suites.
 */
export async function startHarness() {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  const load = (path) => server.ssrLoadModule(path)
  const stop = () => server.close()
  return { load, stop }
}

/**
 * Mock globalThis.fetch with a route table: (path, init) -> response body.
 * GET-only by default; calls are recorded so tests can assert what the
 * component actually requested.
 */
export function mockFetch(routes, { calls = [] } = {}) {
  globalThis.fetch = async (path, init) => {
    calls.push({ path, method: init?.method ?? 'GET' })
    const handler = routes.find((r) => (typeof r.match === 'string' ? r.match === path : r.match.test(path)))
    if (!handler) throw new Error(`render harness: unexpected fetch ${path}`)
    return {
      ok: true,
      status: 200,
      headers: new Map(),
      json: async () => (typeof handler.body === 'function' ? handler.body() : handler.body),
    }
  }
  return calls
}

/** Restore a no-op fetch after mockFetch (node --test has no real fetch target). */
export function unmockFetch() {
  delete globalThis.fetch
}

/** Prefetch the given queries through the app's api module, then render. */
export async function renderWithQueries({ load, element, queries = [], routerPath }) {
  const { api } = await load('/src/lib/api.ts')
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity } },
  })
  for (const q of queries) {
    await qc.prefetchQuery({ queryKey: q.key, queryFn: () => api(q.path) })
  }
  const html = renderToString(
    createElement(
      QueryClientProvider,
      { client: qc },
      routerPath === undefined
        ? element
        : createElement(
            MemoryRouter,
            { initialEntries: [routerPath] },
            createElement(Routes, null, createElement(Route, { path: routerPath, element })),
          ),
    ),
  )
  return { html, qc }
}

/** Render an element with only a router (no queries needed yet). */
export async function renderRouted(load, element, routerPath) {
  return renderWithQueries({ load, element, queries: [], routerPath })
}

export { assert }
