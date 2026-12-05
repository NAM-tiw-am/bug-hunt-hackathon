// Render tests for AUD-003: /admin/participants now mounts the API-backed
// roster page (pages/admin/Participants.tsx) and the sample-store twin
// (ParticipantsTeams.tsx plus its local-only CsvImportWizard) is deleted, so
// no route can present the seeded local store as the live roster. The tests
// pin the three guarantees:
//   1. the routed page is the API-backed roster (it renders event data fetched
//      through the app's api() module, with no sample-store markers),
//   2. the route table mounts the real page and nothing in src references the
//      removed twin or its CSV wizard,
//   3. the admin sidebar label matches the mounted page.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literal and request-URL fragment
// read from the page source) so key/URL drift fails this suite (PDF-MAJ-4).
// Real fetching and event-driven flows are covered by the client tier in
// tests/render/client/.

import { test } from 'node:test'
import { readFile, readdir } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, grepSrc, assertQueryContract, assert } from './harness.mjs'

const SRC_ROOT = fileURLToPath(new URL('../../src', import.meta.url))
// REM-002 split: admin routes live in the STAFF artifact (StaffApp.tsx); the
// public App entry is ParticipantApp.tsx and carries no admin surface.
const APP_SRC = join(SRC_ROOT, 'StaffApp.tsx')
const PAGE_SRC = join(SRC_ROOT, 'pages/admin/Participants.tsx')
// Issue #106: the shared events-list query lives in the SelectedEvent
// provider now, so its contract is pinned against the provider source.
const SELECTED_EVENT_SRC = join(SRC_ROOT, 'admin/SelectedEvent.tsx')


test('the routed participants page is the API-backed roster, not the sample store twin', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
    const { api } = await load('/src/lib/api.ts')
    const AdminParticipants = (await load('/src/pages/admin/Participants.tsx')).default
    const calls = mockFetch([
      {
        match: '/v1/admin/events',
        body: {
          events: [
            {
              id: '11111111-1111-4111-8111-111111111111',
              slug: 'fall-back',
              name: 'Fall Back 2026',
              // lowercase enum, exactly what the API answers (NIT-27: this
              // fixture used to carry an uppercase 'Live' the API never sends)
              status: 'live',
              starts_at: null,
              ends_at: null,
              timezone: 'Asia/Kolkata',
              max_participants: 120,
              max_teams: 30,
              rules_version: 1,
              config_version: 1,
            },
          ],
          next_cursor: null,
          total: 1,
        },
      },
    ])
    // Prefetch the SelectedEvent provider's events query through the app's
    // api() module so the tested path is the real wiring: provider ->
    // useQuery -> api -> fetch (the page consumes the provider's context).
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity } },
    })
    await qc.prefetchQuery({ queryKey: ['admin-events'], queryFn: () => api('/v1/admin/events') })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/participants'] },
          createElement(AuthProvider, null, createElement(SelectedEventProvider, null, createElement(AdminParticipants))),
        ),
      ),
    )
    assert.ok(html.includes('Accounts are created by administrators only'), 'the real roster page copy renders')
    assert.ok(html.includes('Fall Back 2026'), 'event data is fetched from the admin events API')
    assert.ok(html.includes('Select event'), 'the event selector renders from API data')
    // The sample-store twin's markers must not appear on the routed page.
    assert.ok(!html.includes('Sample local store'), 'no sample-store disclaimer may render')
    assert.ok(!html.includes('Import CSV'), 'no local-only CSV wizard entry may render')
    assert.ok(!html.includes('Add participant'), 'no local-store participant button may render')
    assert.ok(!html.includes('Participants &amp; Teams'), 'the mock twin title must not render')
    assert.equal(calls.length, 1)
    assert.equal(calls[0].path, '/v1/admin/events')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('no route mounts the sample data twin; /admin/participants routes to the real page', async () => {
  const appSrc = await readFile(APP_SRC, 'utf8')
  // Round 3 (m10): intent regexes instead of exact source strings - an
  // innocent reformat (quote style, attribute order) must not break them.
  assert.ok(
    /import\s+AdminParticipants\s+from\s+["']\.\/pages\/admin\/Participants["']/.test(appSrc),
    'StaffApp.tsx must import the API-backed participants page',
  )
  assert.ok(
    /<Route\b[^>]*path=["']participants["'][^>]*element=\{[^}]*<AdminParticipants\s*\/>[^}]*\}/.test(appSrc),
    'the participants route must mount the real page',
  )
  // The twin and its local-only CSV wizard are deleted, and no source file
  // references either, so no route can mount them.
  const refs = await grepSrc(['ParticipantsTeams', 'CsvImportWizard'])
  assert.deepEqual(refs, [], 'no source file may reference the removed twin or its CSV wizard')
  assert.ok(!existsSync(join(SRC_ROOT, 'pages/admin/ParticipantsTeams.tsx')), 'the twin page must be deleted')
  assert.ok(!existsSync(join(SRC_ROOT, 'admin/CsvImportWizard.tsx')), 'the local-only CSV wizard must be deleted')
})

test('the admin sidebar labels the participants section to match the mounted page', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const { AdminShell } = await load('/src/admin/AdminShell.tsx')
    mockFetch([])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/participants'] },
          createElement(
            AuthProvider,
            null,
            createElement(AdminShell, null, createElement('div', null, 'ROSTER-PAGE-CONTENT')),
          ),
        ),
      ),
    )
    assert.ok(html.includes('ROSTER-PAGE-CONTENT'), 'the shell mounts its routed page content')
    assert.ok(/>Participants</.test(html), 'the sidebar uses the label of the mounted page')
    assert.ok(!html.includes('Participants &amp; Teams'), 'the mock twin sidebar label must be gone')
  } finally {
    unmockFetch()
    await stop()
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
