// Render tests for the REAL admin Participants page's own states (TODO
// section 4 / AUD-042: loading, error, retry, role and empty-data states on
// the real Participants/Operations pages). admin_participants_route.test.mjs
// pins WHICH page the route mounts; these tests pin the page's query-driven
// branches:
//   - LOADING: the events query has no data, so the "Loading events" shell
//     renders and no event-scoped panel mounts;
//   - ERROR: the events fetch is REJECTED outright (the harness throws on
//     unmatched routes); the page stays fail-closed. The retryable shared
//     error banner is rendered by AdminShell and is covered in the client tier;
//   - EMPTY: the events list answers an empty array; only the selector
//     placeholder renders and no roster/registration panels appear;
//   - ROLE: the admin-only staff registration panel renders for an
//     authenticated admin, not for an organizer, and not while the session
//     is restoring (fail-closed, the real AuthProvider's SSR state).
//
// The authed role renders use the real AuthContext with controlled values
// (harness exposeAuthContext) because renderToString never runs effects, so
// the real provider cannot reach the authed state in a server render; its
// own wiring is covered by auth_provider.test.mjs.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literal and request-URL fragment
// read from the page source) so key/URL drift fails this suite (PDF-MAJ-4).
// Real fetching and event-driven flows are covered by the client tier in
// tests/render/client/.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, exposedAuthContext, clearExposedAuthContext, mockFetch, unmockFetch, plainText, authValue, assertQueryContract, assert } from './harness.mjs'

const PAGE_SRC = fileURLToPath(new URL('../../src/pages/admin/Participants.tsx', import.meta.url))
// Issue #106: the shared events-list query lives in the SelectedEvent
// provider now, so its contract is pinned against the provider source.
const SELECTED_EVENT_SRC = fileURLToPath(new URL('../../src/admin/SelectedEvent.tsx', import.meta.url))

// MIN-26: zero-request claims in a string render describe an artifact, not
// a behavioral contract (no effects run server-side); the client tier in
// tests/render/client/ is the tier where real fetching is exercised.
const SSR_ZERO_REQUESTS_NOTE =
  'SSR tier: zero requests is an artifact of string rendering (no effects run), not a behavioral guarantee - the client tier in client/ covers real fetching'


const ADMIN = {
  id: '55555555-5555-4555-8555-555555555555',
  email: 'admin@example.com',
  name: 'Root Admin',
  role: 'admin',
  team: null,
  rules_accepted: true,
  rules_version: 1,
}

const ORGANIZER = {
  id: '66666666-6666-4666-8666-666666666666',
  email: 'organizer@example.com',
  name: 'Kalpesh',
  role: 'organizer',
  team: null,
  rules_accepted: true,
  rules_version: 1,
}

async function renderPage(harness, { value, queries = [] }) {
  const Participants = (await harness.load('/src/pages/admin/Participants.tsx')).default
  const { AuthProvider } = await harness.load('/src/lib/auth.tsx')
  const { SelectedEventProvider } = await harness.load('/src/admin/SelectedEvent.tsx')
  const { api } = await harness.load('/src/lib/api.ts')
  const qc = new QueryClient({
    // retryOnMount: false keeps the observer from flipping the cached error
    // back to pending+fetching during the render (admin_levels suite trick).
    defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
  })
  for (const q of queries) {
    if (q.reject) {
      await qc.fetchQuery({ queryKey: q.key, queryFn: () => api(q.path) }).catch(() => undefined)
    } else {
      await qc.prefetchQuery({ queryKey: q.key, queryFn: () => api(q.path) })
    }
  }
  const content = createElement(SelectedEventProvider, null, createElement(Participants))
  // Without a controlled value the page renders under the REAL AuthProvider
  // (its SSR state is the restoring session); with one, the real
  // AuthContext is fed the given value so the page's role branches render.
  const authElement =
    value === undefined ? createElement(AuthProvider, null, content) : createElement(exposedAuthContext().Provider, { value }, content)
  const html = renderToString(
    createElement(
      QueryClientProvider,
      { client: qc },
      createElement(
        MemoryRouter,
        { initialEntries: ['/admin/participants'] },
        createElement(
          Routes,
          null,
          createElement(Route, {
            path: '/admin/participants',
            element: authElement,
          }),
        ),
      ),
    ),
  )
  return { html, qc }
}

test('the Participants page renders its loading shell before the events list resolves', async () => {
  const harness = await startHarness()
  try {
    const calls = mockFetch([])
    const { html } = await renderPage(harness, { queries: [] })
    assert.ok(html.includes('Loading events'), 'the loading shell for the events query renders')
    assert.ok(html.includes('Accounts are created by administrators only'), 'the page copy still renders')
    assert.ok(!html.includes('Register participant'), 'no event-scoped registration panel while loading')
    assert.ok(!html.includes('Registered participant roster'), 'no roster panel while loading')
    assert.ok(!html.includes('Connection problem'), 'pending is not an error')
    assert.equal(
      calls.length,
      0,
      'no fetch in this render (queries fetch on mount effects, which SSR never runs). '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('a rejected events fetch keeps Participants fail-closed while AdminShell owns recovery UI', async () => {
  const harness = await startHarness()
  try {
    // No route matches /v1/admin/events: the harness rejects the fetch, which
    // api() normalizes to a NETWORK ApiRequestError. The fetch lives in the
    // SelectedEvent provider (issue #106). The page has no retry banner of its
    // own; AdminShell renders the shared retryable error surface, tested in
    // selected_event_provider.test.mjs.
    const calls = mockFetch([])
    const { html } = await renderPage(harness, {
      queries: [{ key: ['admin-events'], path: '/v1/admin/events?limit=200', reject: true }],
    })
    assert.ok(html.includes('id="participants-event"'), 'the event selector still renders')
    assert.ok(html.includes('Select event'), 'the selector placeholder renders')
    assert.ok(!html.includes('Loading events'), 'the loading shell is replaced by the degraded state')
    // The shell error banner is intentionally outside this page-only SSR render.
    // The error path must not leak a half-loaded roster or selector data:
    // the selector keeps only its placeholder option.
    assert.ok(!html.includes('Register participant'), 'no registration panel renders on error')
    assert.ok(!html.includes('Registered participant roster'), 'no roster panel renders on error')
    assert.equal((html.match(/<option/g) ?? []).length, 1, 'the selector carries only its placeholder option on error')
    // The rejected request is still on the wire log (recorded before matching).
    assert.equal(calls.length, 1, 'the rejected events GET was attempted once')
    assert.equal(calls[0].path, '/v1/admin/events?limit=200')
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('an empty events list renders only the selector placeholder and no roster panels', async () => {
  const harness = await startHarness()
  try {
    const calls = mockFetch([{ match: '/v1/admin/events?limit=200', body: { events: [] } }])
    const { html } = await renderPage(harness, {
      queries: [{ key: ['admin-events'], path: '/v1/admin/events?limit=200' }],
    })
    assert.ok(html.includes('id="participants-event"'), 'the event selector still renders')
    assert.ok(html.includes('Select event'), 'the selector placeholder renders')
    assert.ok(!html.includes('Loading events'), 'the loading shell is gone with an answer')
    assert.ok(!html.includes('Connection problem'), 'empty data is not an error')
    // No event is selected (selection lands in a mount effect, which SSR does
    // not run), so no event-scoped panel may mount.
    assert.ok(!html.includes('Register participant'), 'no registration panel without a selected event')
    assert.ok(!html.includes('Registered participant roster'), 'no roster panel without a selected event')
    assert.ok(!html.includes('No teams'), 'no teams empty-state without a selected event')
    assert.equal(calls.length, 1, 'exactly the events list GET fired')
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('the admin-only registration panels follow the session role (admin yes, organizer no, restoring no)', async () => {
  const harness = await startHarness({ exposeAuthContext: true })
  try {
    const { AuthProvider } = await harness.load('/src/lib/auth.tsx')
    const { SelectedEventProvider } = await harness.load('/src/admin/SelectedEvent.tsx')
    const Participants = (await harness.load('/src/pages/admin/Participants.tsx')).default
    const calls = mockFetch([{ match: '/v1/admin/events?limit=200', body: { events: [] } }])

    // Admin: the staff registration panel + its step-up gate render.
    const { html: adminHtml } = await renderPage(harness, {
      value: authValue(ADMIN),
      queries: [{ key: ['admin-events'], path: '/v1/admin/events?limit=200' }],
    })
    assert.ok(adminHtml.includes('Register staff account'), 'the admin sees the staff registration panel')
    assert.ok(
      adminHtml.includes('Confirm identity for privileged operations'),
      'the admin sees the step-up panel for privileged operations',
    )
    assert.ok(adminHtml.includes('Staff and participant registration'), 'the step-up note names the gated operations')

    // Organizer: read-only roster view, no admin-only panels.
    const { html: organizerHtml } = await renderPage(harness, {
      value: authValue(ORGANIZER),
      queries: [{ key: ['admin-events'], path: '/v1/admin/events?limit=200' }],
    })
    assert.ok(!organizerHtml.includes('Register staff account'), 'the organizer must not see staff registration')
    assert.ok(
      !organizerHtml.includes('Confirm identity for privileged operations'),
      'the organizer has no step-up panel for admin operations',
    )
    assert.ok(
      organizerHtml.includes('Accounts are created by administrators only'),
      'the organizer still gets the roster page copy',
    )

    // Restoring session (the real provider's SSR state): fail-closed - the
    // page renders for nobody until a role is known.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const { api } = await harness.load('/src/lib/api.ts')
    await qc.prefetchQuery({ queryKey: ['admin-events'], queryFn: () => api('/v1/admin/events?limit=200') })
    const restoringHtml = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/participants'] },
          createElement(
            SelectedEventProvider,
            null,
            createElement(AuthProvider, null,
              createElement(Routes, null, createElement(Route, { path: '/admin/participants', element: createElement(Participants) })),
            ),
          ),
        ),
      ),
    )
    assert.ok(!restoringHtml.includes('Register staff account'), 'no staff registration while the session restores')
    assert.equal(calls.length, 3, 'one events GET per render')
    assert.ok(calls.every((c) => c.path === '/v1/admin/events?limit=200'))
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await harness.stop()
  }
})

test("query contract: the prefetched keys and URLs appear in the pages' real queryFns (PDF-MAJ-4)", async () => {
  // The SSR prefetch is test-owned; the fixtures above are aligned to the
  // component, and this pin reads the real source so future key/URL drift
  // fails here instead of rendering green from the prefetched cache. The
  // events list moved to the SelectedEvent provider (issue #106); the pin
  // moves with the key instead of being deleted.
  const selectedEventSrc = await readFile(SELECTED_EVENT_SRC, 'utf8')
  assertQueryContract(
    selectedEventSrc,
    [{ key: "['admin-events']", url: '/v1/admin/events?' }],
    'src/admin/SelectedEvent.tsx',
  )
})
