// Render tests for the admin route guard (TODO section 4 / AUD-042): the
// RequireRole wrapper that every /admin route mounts. The four branches of
// the guard are pinned against the REAL components:
//   1. loading (session restore in flight, the only state the real
//      AuthProvider can reach under renderToString - effects never run
//      server-side, so the console must stay fail-closed): the
//      "Checking session" / "Restoring session" shell renders and no admin
//      request leaves the browser;
//   2. an authenticated participant is DENIED: the EX-403 access panel, the
//      role-explaining copy, and (an SSR-tier artifact of string
//      rendering, not a behavioral guarantee - the client tier in client/
//      covers real fetching) zero console requests;
//   3. an authenticated organizer is ALLOWED: the routed admin page mounts
//      inside the real shell;
//   4. an anonymous visitor is redirected to the staff sign-in page
//      (/admin/login under the REM-002 split: the staff artifact has no
//      participant /login route).
//
// The authed/anon branches need a non-loading context VALUE. renderToString
// never runs effects, so the provider cannot reach those states in a server
// render; instead the tests feed the provider's REAL AuthContext (exposed by
// the harness plugin) with a controlled value that matches the documented
// AuthContextValue shape. The provider's own production of that value is
// covered by auth_provider.test.mjs (loading state, login/logout wiring).
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// routed page's real queryFn (exact queryKey literal and request-URL
// fragment read from the page source) so key/URL drift fails this suite
// (PDF-MAJ-4). Real fetching and event-driven flows are covered by the
// client tier in tests/render/client/.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { startHarness, exposedAuthContext, clearExposedAuthContext, mockFetch, unmockFetch, plainText, authValue, assertQueryContract, assert } from './harness.mjs'

const CHROME_SRC = fileURLToPath(new URL('../../src/components/chrome.tsx', import.meta.url))

// MIN-26: zero-request claims in a string render describe an artifact, not
// a behavioral contract (no effects run server-side); the client tier in
// tests/render/client/ is the tier where real fetching is exercised.
const SSR_ZERO_REQUESTS_NOTE =
  'SSR tier: zero requests is an artifact of string rendering (no effects run), not a behavioral guarantee - the client tier in client/ covers real fetching'
const PARTICIPANTS_SRC = fileURLToPath(new URL('../../src/pages/admin/Participants.tsx', import.meta.url))
// Issue #106: the shared events-list query lives in the SelectedEvent
// provider now, so its contract is pinned against the provider source.
const SELECTED_EVENT_SRC = fileURLToPath(new URL('../../src/admin/SelectedEvent.tsx', import.meta.url))

/**
 * react-dom/server inserts `<!-- -->` separators between adjacent text
 * expressions, so composed copy is asserted against a normalized copy of the
 * markup (the surrounding literal text keeps its own spaces).
 */

const PARTICIPANT = {
  id: '44444444-4444-4444-8444-444444444444',
  email: 'p1.team1@example.com',
  name: 'Asha',
  role: 'participant',
  team: null,
  rules_accepted: true,
  rules_version: 1,
}

const ORGANIZER = {
  id: '55555555-5555-4555-8555-555555555555',
  email: 'organizer@example.com',
  name: 'Kalpesh',
  role: 'organizer',
  team: null,
  rules_accepted: true,
  rules_version: 1,
}


/** Render the whole real STAFF App at the given URL inside the given auth context value. */
async function renderApp(harness, { value, url, queries = [] }) {
  // REM-002 split: /admin lives in the staff artifact (StaffApp.tsx).
  const App = (await harness.load('/src/StaffApp.tsx')).default
  const { api } = await harness.load('/src/lib/api.ts')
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
      createElement(
        MemoryRouter,
        { initialEntries: [url] },
        createElement(exposedAuthContext().Provider, { value }, createElement(App)),
      ),
    ),
  )
  return { html, qc }
}

test('the real AuthProvider boots the guard into the fail-closed restoring shell', async () => {
  // While the session restores, /admin must render the "Checking session"
  // shell only: no console chrome, no four-level controls, and no admin
  // request may leave the browser. Zero requests in a string render is
  // an artifact (no effects run), not a behavioral guarantee - the
  // client tier in client/ covers real fetching. This is the only state the real
  // AuthProvider can reach under renderToString (its restore runs in an
  // effect, which a server render never executes), and it is exactly the
  // fail-closed state the guard must hold.
  const harness = await startHarness()
  try {
    const { AuthProvider } = await harness.load('/src/lib/auth.tsx')
    // REM-002 split: /admin lives in the staff artifact (StaffApp.tsx).
    const App = (await harness.load('/src/StaffApp.tsx')).default
    const calls = mockFetch([])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/operations'] },
          createElement(AuthProvider, null, createElement(App)),
        ),
      ),
    )
    assert.ok(html.includes('Checking session'), 'the guard states the session check is in flight')
    assert.ok(html.includes('Restoring session'), 'the restoring-session shell renders')
    assert.ok(!html.includes('Organizer console'), 'no console page may render while restoring')
    assert.ok(!html.includes('Access denied'), 'the deny panel is for known roles, not the loading state')
    assert.equal(
      calls.length,
      0,
      'no request in this render while the session is unknown. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('RequireRole denies an authenticated participant on /admin (EX-403, no console requests)', async () => {
  const harness = await startHarness({ exposeAuthContext: true })
  try {
    const calls = mockFetch([])
    const { html } = await renderApp(harness, { value: authValue(PARTICIPANT), url: '/admin/participants' })
    assert.ok(html.includes('Access denied'), 'the access-denied panel renders')
    assert.ok(html.includes('EX-403'), 'the exhibit number of the deny panel renders')
    assert.ok(plainText(html).includes('This console area is for organizer and admin accounts'),
      'the panel names the roles the area is for')
    assert.ok(
      plainText(html).includes('You are signed in as p1.team1@example.com with the participant role'),
      'the panel states who is signed in with which role',
    )
    // The Open console link uses the provider's own homePathFor decision
    // (demo builds route participants to the arena prototype, production
    // builds to the server-driven dashboard - the module owns the branch).
    const { homePathFor } = await harness.load('/src/lib/auth.tsx')
    assert.ok(
      html.includes(`href="${homePathFor('participant')}"`),
      'the Open console link targets the participant home path (homePathFor)',
    )
    // The routed page behind the guard never mounts: no roster copy, no shell.
    assert.ok(!html.includes('Accounts are created by administrators only'), 'the participants page must not mount')
    assert.ok(!html.includes('Select event'), 'the event selector of the guarded page must not mount')
    assert.equal(
      calls.length,
      0,
      'a denied principal fires no admin request in this render. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await harness.stop()
  }
})

test('RequireRole allows an authenticated organizer into /admin and mounts the routed page', async () => {
  const harness = await startHarness({ exposeAuthContext: true })
  try {
    const calls = mockFetch([])
    const { html } = await renderApp(harness, { value: authValue(ORGANIZER), url: '/admin/participants' })
    // The real shell + the real routed page mount for the organizer.
    assert.ok(html.includes('BUG HUNT CTF'), 'the admin shell chrome renders')
    assert.ok(html.includes('Accounts are created by administrators only'), 'the routed participants page copy renders')
    assert.ok(html.includes('<span>Participants</span>'), 'the shell sidebar lists the participants section')
    assert.ok(html.includes('id="participants-event"'), 'the event selector of the real page renders')
    // The events query has no data in this render, so the page renders its
    // own loading surface (not an error, not a crash).
    assert.ok(html.includes('Loading events'), 'the page renders its loading shell without prefetched events')
    assert.ok(!html.includes('Access denied'), 'an allowed role must not see the deny panel')
    assert.equal(
      calls.length,
      0,
      'no request in this render (queries fetch on mount effects, which a server render never runs). '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await harness.stop()
  }
})

test('an anonymous visitor is navigated to the staff sign-in page and no console content renders', async () => {
  const harness = await startHarness({ exposeAuthContext: true })
  try {
    const calls = mockFetch([])
    const { html } = await renderApp(harness, { value: authValue(null, 'anon'), url: '/admin/participants' })
    // Navigate renders no markup under renderToString (the navigation is
    // queued for the effect phase), so the observable contract is: nothing
    // from the guarded area renders at all. The redirect targets are pinned
    // on the guard source the same way admin_reset_removal pins removed
    // routes: the shared guard defaults to the participant /login, and the
    // STAFF app passes loginPath="/admin/login" (REM-002 Wave 4: unauthen-
    // ticated staff land on the staff sign-in page, never the public one).
    assert.equal(html.trim(), '', 'the anonymous branch must emit no markup at all')
    // Round 3 (m10): intent regex instead of an exact source string - an
    // innocent reformat (attribute order, quotes) must not break the check.
    const chromeSrc = await readFile(CHROME_SRC, 'utf8')
    assert.ok(
      /loginPath\s*=\s*["']\/login["']/.test(chromeSrc),
      'the shared guard defaults anonymous visitors to the participant /login',
    )
    assert.ok(
      /<Navigate\b[^>]*to=\{loginPath\}[^>]*state=\{\{\s*from:\s*location\.pathname\s*\}\}/.test(chromeSrc),
      'the guard source must send anonymous visitors to the sign-in page preserving the location',
    )
    const staffAppSrc = await readFile(
      fileURLToPath(new URL('../../src/StaffApp.tsx', import.meta.url)),
      'utf8',
    )
    assert.ok(
      /loginPath=["']\/admin\/login["']/.test(staffAppSrc),
      'the staff app routes anonymous visitors to its own /admin/login',
    )
    assert.equal(
      calls.length,
      0,
      'an anonymous principal fires no admin request in this render. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await harness.stop()
  }
})

test("query contract: the prefetched keys and URLs appear in the routed pages' real queryFns (PDF-MAJ-4)", async () => {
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
