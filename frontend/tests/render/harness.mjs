// React render harness for participant-workspace components (work-list
// section 4: "No React-render test harness").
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
// string render is enough to assert the states the work-list names
// (loading, error, empty, populated, banners, buttons); interaction
// semantics stay covered by the lib-level state-machine tests.
//
// NOTE: this suite must be run as `npm test` or `node --test` from
// frontend/ (directory args with a trailing slash confuse Node's runner).

import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { renderToString } from 'react-dom/server'
import { createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

/** The fetch that was installed before mockFetch, restored by unmockFetch. */
let savedFetch = null

/**
 * Property name the exposeAuthContext plugin publishes the private AuthContext
 * under. The context object itself is module-private in src/lib/auth.tsx (by
 * design: pages consume it through useAuth()), so tests that need to render
 * the authed/anon branches of a guard cannot construct their own provider
 * value without it. The plugin below appends ONE plain statement to the
 * module (no export rewriting, so it is safe in any plugin order relative to
 * the React and SSR transforms) and only exists on harness servers started
 * with { exposeAuthContext: true }.
 */
const AUTH_CONTEXT_PROP = '__bhctfRenderHarnessAuthContext'

function exposeAuthContextPlugin() {
  return {
    name: 'render-harness-expose-auth-context',
    enforce: 'post',
    transform(code, id) {
      if (id.split('?')[0].endsWith('/src/lib/auth.tsx')) {
        return {
          code: `${code}\n;globalThis.${AUTH_CONTEXT_PROP} = AuthContext;\n`,
          map: null,
        }
      }
      return undefined
    },
  }
}

/**
 * The real AuthContext object from src/lib/auth.tsx (the same object
 * AuthProvider feeds). Only available on a harness started with
 * { exposeAuthContext: true }; tests use it to render the context with a
 * controlled VALUE while keeping the real provider wiring and the real guard
 * components. The value shape is the AuthContextValue interface the module
 * documents (user/status/sessionRevoked/login/logout/refreshMe/acceptRules).
 */
export function exposedAuthContext() {
  const ctx = globalThis[AUTH_CONTEXT_PROP]
  if (!ctx) {
    throw new Error('render harness: start the harness with { exposeAuthContext: true } before reading the context')
  }
  return ctx
} 

/** Drop the side-channel property after the tests in a file finished. */
export function clearExposedAuthContext() {
  delete globalThis[AUTH_CONTEXT_PROP]
}

/**
 * One Vite SSR server. Each call starts a fresh server; tests that only
 * render share nothing mutable (query caches, fetch mocks), so per-test
 * servers keep isolation simple at ~40ms each. Keep the server alive
 * across a file's tests only if its modules hold no per-test state.
 */
export async function startHarness({ exposeAuthContext = false } = {}) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
    plugins: exposeAuthContext ? [exposeAuthContextPlugin()] : [],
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
  if (savedFetch === null) savedFetch = globalThis.fetch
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

/** Restore the fetch that was installed before mockFetch. */
export function unmockFetch() {
  if (savedFetch !== null) globalThis.fetch = savedFetch
  else delete globalThis.fetch
  savedFetch = null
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
