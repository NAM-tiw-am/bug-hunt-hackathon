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
import { readdir, readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { createServer } from 'vite'
import { renderToString } from 'react-dom/server'
import { createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const SRC_ROOT = fileURLToPath(new URL('../../src', import.meta.url))

/* ---------- shared render-suite helpers (PDF-NIT-29) ----------
 * These used to be per-suite copies; they live here so every SSR suite and
 * the client tier assert composed text and read sources the same way. */

/**
 * react-dom/server emits `2<!-- --> total` for adjacent text expressions, so
 * composed copy must be matched with a separator-insensitive pattern instead
 * of plain includes().
 */
export function hasText(html, text) {
  const re = new RegExp(
    text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/ /g, '(?:\\s*<!--\\s*-->\\s*|\\s+)'),
  )
  return re.test(html)
}

/** Strip react-dom/server's `<!-- -->` text separators for plain includes. */
export function plainText(html) {
  return html.replaceAll('<!-- -->', '')
}

/** Every .ts/.tsx file under src/ containing any of the given needles. */
export async function grepSrc(needles) {
  const hits = []
  async function walk(dir) {
    for (const entry of await readdir(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        await walk(full)
        continue
      }
      if (!/\.(ts|tsx)$/.test(entry.name)) continue
      const text = await readFile(full, 'utf8')
      for (const needle of needles) {
        if (text.includes(needle)) hits.push(`${full} contains ${needle}`)
      }
    }
  }
  await walk(SRC_ROOT)
  return hits
}

/**
 * A context value shaped exactly like the AuthContextValue the provider
 * memoizes (the controlled-value shape the guard and role suites feed the
 * exposed real AuthContext).
 */
export function authValue(user, status = 'authed') {
  return {
    user,
    status,
    sessionRevoked: false,
    login: async () => {},
    logout: async () => {},
    refreshMe: async () => {},
    acceptRules: async () => {},
  }
}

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
const SELECTED_EVENT_CONTEXT_PROP = '__bhctfRenderHarnessSelectedEventContext'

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

function exposeSelectedEventContextPlugin() {
  return {
    name: 'render-harness-expose-selected-event-context',
    enforce: 'post',
    transform(code, id) {
      if (id.split('?')[0].endsWith('/src/admin/SelectedEvent.tsx')) {
        return {
          code: `${code}\n;globalThis.${SELECTED_EVENT_CONTEXT_PROP} = SelectedEventContext;\n`,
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
 * The real SelectedEventContext object from src/admin/SelectedEvent.tsx (the
 * same object SelectedEventProvider feeds). Only available on a harness
 * started with { exposeSelectedEventContext: true }; tests use it to render a
 * page with a CONTROLLED selected event while keeping the real hook wiring
 * (the context object itself is module-private by design: pages consume it
 * through useSelectedEvent()). The value shape is SelectedEventContextValue
 * (events/event/eventId/setEventId/selectCreatedEvent/isLoading/isError/
 * error/refetch).
 */
export function exposedSelectedEventContext() {
  const ctx = globalThis[SELECTED_EVENT_CONTEXT_PROP]
  if (!ctx) {
    throw new Error('render harness: start the harness with { exposeSelectedEventContext: true } before reading the context')
  }
  return ctx
}

/** Drop the side-channel property after the tests in a file finished. */
export function clearExposedSelectedEventContext() {
  delete globalThis[SELECTED_EVENT_CONTEXT_PROP]
}

/**
 * One Vite SSR server. Each call starts a fresh server; tests that only
 * render share nothing mutable (query caches, fetch mocks), so per-test
 * servers keep isolation simple at ~40ms each. Keep the server alive
 * across a file's tests only if its modules hold no per-test state.
 */
export async function startHarness({ exposeAuthContext = false, exposeSelectedEventContext = false } = {}) {
  const plugins = []
  if (exposeAuthContext) plugins.push(exposeAuthContextPlugin())
  if (exposeSelectedEventContext) plugins.push(exposeSelectedEventContextPlugin())
  const server = await createServer({
    configFile: './vite.config.ts',
    // `ws: false` is load-bearing in Vite 8: middlewareMode alone still spins
    // up a real WebSocket server per call site (hmr: false does NOT stop it —
    // only config.server.ws === false short-circuits createWebSocketServer),
    // and those per-suite ws servers were the teardown-flake source swept out
    // of frontend/tests in PR #124. Keep it on every middlewareMode
    // createServer call site, including new suites; the
    // vite_middleware_ws_guard test enforces that policy tree-wide.
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
    plugins,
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
    calls.push({ path, method: init?.method ?? 'GET', body: init?.body })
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
    if (q.infinite) {
      // Offset-paginated sections (useInfiniteQuery) read the cached
      // { pages, pageParams } shape, so prefetch through the infinite API.
      await qc.prefetchInfiniteQuery({
        queryKey: q.key,
        queryFn: () => api(q.path),
        initialPageParam: q.initialPageParam ?? 0,
      })
    } else {
      await qc.prefetchQuery({ queryKey: q.key, queryFn: () => api(q.path) })
    }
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

/**
 * SSR-tier query-contract pin (PDF-MAJ-4). The prefetch in renderWithQueries
 * above is TEST-owned: a component whose query key or request URL drifted
 * would still render from the prefetched cache and the suite would stay
 * green against a broken query. This pin closes that gap for the
 * string-render tier: it reads the page's ACTUAL source and asserts that
 * every contract the suite's prefetch relies on — the exact queryKey literal
 * and the exact request-URL fragment — still appears verbatim in the
 * component's real queryFn. Component is truth: if this pin fails, fix the
 * suite's fixture to match the component; never weaken the pin.
 *
 * @param {string} src the page source text (read with fs from src/pages/...)
 * @param {Array<{key: string, url?: string}>} entries one per prefetched query
 * @param {string} page module path used in failure messages
 */
export function assertQueryContract(src, entries, page) {
  for (const e of entries) {
    assert.ok(
      src.includes(e.key),
      `${page}: the component's real queryFn must still declare the query key ${e.key} that this SSR suite prefetches (PDF-MAJ-4). If the component moved the key, update the suite's fixture to match it — do not delete the pin.`,
    )
    if (e.url) {
      assert.ok(
        src.includes(e.url),
        `${page}: the component's real queryFn must still fetch ${e.url} (PDF-MAJ-4). If the component changed the URL, fix the suite's fixture to match it — do not delete the pin.`,
      )
    }
  }
}

export { assert }
