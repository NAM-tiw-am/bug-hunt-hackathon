// Render tests for the AUD-004 four-level operations section on the admin
// console (frontend/src/pages/admin/Dashboard.tsx): the admin_levels.py
// family finally has frontend callers. Asserts the real GET wiring (live
// stage rows with kind/ordinal, the team/member progress matrix, the
// challenge version list for option binding), the role gate that mirrors
// the backend's require_organizer (organizer and admin act, every other
// principal sees nothing and (an SSR-tier artifact of string rendering,
// not a behavioral guarantee - the client tier in client/ covers real
// fetching) fires no admin-levels request), the step-up
// error surface, and the exact POST paths and bodies the controls send.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literals and request-URL
// fragments read from the page source) so key/URL drift fails this suite
// (PDF-MAJ-4). Real fetching and event-driven flows are covered by the
// client tier in tests/render/client/.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, hasText, assertQueryContract, assert } from './harness.mjs'

const EVENT_ID = '11111111-1111-4111-8111-111111111111'
const TEAM_A = '22222222-2222-4222-8222-222222222222'
const TEAM_B = '33333333-3333-4333-8333-333333333333'

const PAGE_SRC = fileURLToPath(new URL('../../src/pages/admin/Dashboard.tsx', import.meta.url))
const LIVE_HOOK_SRC = fileURLToPath(new URL('../../src/admin/useAdminLive.ts', import.meta.url))

// MIN-26: zero-request claims in a string render describe an artifact, not
// a behavioral contract (no effects run server-side); the client tier in
// tests/render/client/ is the tier where real fetching is exercised.
const SSR_ZERO_REQUESTS_NOTE =
  'SSR tier: zero requests is an artifact of string rendering (no effects run), not a behavioral guarantee - the client tier in client/ covers real fetching'

/**
 * react-dom/server emits `2<!-- --> total` for text-expression adjacency, so
 * match composed text with a separator-insensitive pattern (same approach as
 * participant_pages.test.mjs).
 */

/** GET /v1/admin/events/{id}/live fixture with the four level stages. */
function livePayload() {
  const stage = (id, name, ordinal, status, kind) => ({
    id,
    name,
    kind,
    ordinal,
    status,
    starts_at: null,
    ends_at: null,
    results_published_at: null,
    config: {},
  })
  return {
    teams: 2,
    participants_online_estimate: 3,
    submission_counts: { received: 2 },
    job_queue: { oldest_queued_age_s: 0, dead_letters: 0 },
    review_backlog: 0,
    stages: [
      stage('st-main', 'Main round', 1, 'draft', 'main'),
      stage('st-l1', 'Level 1: Find the Bugs', 1, 'draft', 'level'),
      stage('st-l2', 'Level 2: Trace the Cross-File Defect', 2, 'active', 'level'),
      stage('st-l3', 'Level 3: Repair and Side Quest', 3, 'draft', 'level'),
      stage('st-l4', 'Level 4: Tests and Documentation', 4, 'draft', 'level'),
    ],
    health: { database_app: 'up', database_gt: 'up', clock: null },
    kill_switches: {},
  }
}

/** GET /v1/admin/events/{id}/progress fixture (team/member level matrix). */
function progressPayload() {
  return {
    event_id: EVENT_ID,
    level_count: 4,
    teams: [
      {
        team_id: TEAM_A,
        team_name: 'Team Marina',
        repo_option: 'marina',
        lock_source: 'team_choice',
        members: [
          {
            name: 'Asha',
            pointer: { level_no: 2, node: 'trace' },
            levels: { 1: 'submitted', 2: 'in_progress', 3: 'locked', 4: 'locked' },
          },
          {
            name: 'Bilal',
            pointer: null,
            levels: { 1: 'available', 2: 'locked', 3: 'locked', 4: 'locked' },
          },
        ],
      },
      {
        team_id: TEAM_B,
        team_name: 'Team Harbor',
        repo_option: 'harbor',
        lock_source: 'admin_override',
        members: [
          { name: 'Chen', pointer: null, levels: { 1: 'available', 2: 'locked', 3: 'locked', 4: 'locked' } },
        ],
      },
    ],
  }
}

/** GET /v1/admin/events/{id}/challenges fixture (safe metadata only). */
function challengesPayload() {
  return {
    challenges: [
      {
        id: 'cv-1',
        slug: 'marina-clean',
        title: 'Marina clean tree',
        version: 1,
        status: 'published',
        content_hash: 'abc123',
        frozen_at: null,
        published_at: '2026-12-01T10:00:00Z',
        created_at: '2026-12-01T09:00:00Z',
      },
    ],
  }
}

/** The three admin GET routes the section reads. */
function sectionRoutes() {
  return [
    { match: `/v1/admin/events/${EVENT_ID}/live`, body: livePayload() },
    { match: `/v1/admin/events/${EVENT_ID}/progress`, body: progressPayload() },
    { match: `/v1/admin/events/${EVENT_ID}/challenges`, body: challengesPayload() },
  ]
}

/** Install the section routes on the wire and return the call log. */
function mockSectionRoutes() {
  return mockFetch(sectionRoutes())
}

function sectionQueries() {
  return [
    { key: ['admin-live', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/live` },
    { key: ['admin-level-progress', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/progress` },
    { key: ['admin-challenge-versions', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/challenges` },
  ]
}

test('Operations section renders the bootstrap, repo options, progress and auto-submit controls for an admin', async () => {
  const { load, stop } = await startHarness()
  try {
    const Dashboard = await load('/src/pages/admin/Dashboard.tsx')
    const calls = mockSectionRoutes()
    const { html } = await renderWithQueries({
      load,
      element: createElement(Dashboard.LevelOperationsSection, { eventId: EVENT_ID, role: 'admin' }),
      queries: sectionQueries(),
      routerPath: '/admin/operations',
    })

    // Bootstrap panel: level stage rows from the live endpoint, bootstrap button.
    assert.ok(html.includes('Four-level bootstrap'), 'bootstrap panel heading renders')
    assert.ok(html.includes('Level 1: Find the Bugs'), 'level 1 stage name renders')
    assert.ok(html.includes('Level 4: Tests and Documentation'), 'level 4 stage name renders')
    assert.ok(hasText(html, '4 of 4 level stages'), 'the level stage count chip shows 4 of 4')
    assert.ok(html.includes('>Bootstrap level stages</button>'), 'the bootstrap control renders')

    // Repository options: step-up gate, usage derived from the progress payload, form.
    assert.ok(html.includes('Repository options'), 'repo options panel heading renders')
    assert.ok(html.includes('step-up required'), 'the step-up gate hint renders on the gated panel')
    assert.ok(html.includes('id="rop-key"'), 'option key input renders')
    assert.ok(html.includes('id="rop-label"'), 'option label input renders')
    assert.ok(html.includes('id="rop-version"'), 'the challenge version select renders')
    assert.ok(html.includes('marina-clean'), 'the real challenge version is offered in the select')
    assert.ok(html.includes('value="cv-1"'), 'the select option carries the version id')
    assert.ok(html.includes('option marina in use'), 'option usage is derived from the progress payload')
    assert.ok(html.includes('organizer override'), 'the admin_override lock source is shown')
    assert.ok(html.includes('>Save option</button>'), 'the step-up gated save control renders')

    // Progress matrix: teams, members, per-level statuses, lock display.
    assert.ok(html.includes('Team progress matrix'), 'progress matrix heading renders')
    assert.ok(html.includes('Team Marina'), 'first team renders')
    assert.ok(html.includes('Team Harbor'), 'second team renders')
    assert.ok(html.includes('Asha') && html.includes('Bilal') && html.includes('Chen'), 'members render')
    assert.ok(hasText(html, 'repo marina'), 'team repository option renders')
    assert.ok(html.includes('team choice'), 'the team_choice lock source renders')
    assert.ok(html.includes('in progress'), 'a per-level status chip renders (in_progress humanized)')
    assert.ok(html.includes('L2 trace'), 'the member pointer renders')
    assert.equal((html.match(/>Override lock</g) ?? []).length, 2, 'each team row offers the override control')
    assert.ok(html.includes(`ovr-reason-${TEAM_A}`), 'the override reason input renders per team')

    // Auto-submit trigger with confirm.
    assert.ok(html.includes('Auto-submit scan'), 'auto-submit panel heading renders')
    assert.ok(html.includes('>Trigger auto-submit</button>'), 'the auto-submit trigger renders')

    // Step-up panel for the two gated operations.
    assert.ok(html.includes('Confirm identity for privileged operations'), 'the step-up panel renders')
    assert.ok(
      html.includes('Repository option changes and repository lock overrides require a fresh password confirmation'),
      'the step-up note names exactly the gated operations',
    )

    // Real wiring: exactly the three admin GETs the section reads.
    assert.equal(
      calls.length,
      3,
      'exactly the three section GETs fired in this render. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
    assert.deepEqual(
      calls.map((c) => c.path).sort(),
      [
        `/v1/admin/events/${EVENT_ID}/challenges`,
        `/v1/admin/events/${EVENT_ID}/live`,
        `/v1/admin/events/${EVENT_ID}/progress`,
      ].sort(),
    )
    assert.ok(calls.every((c) => c.method === 'GET'))
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Operations controls render for the organizer and stay hidden for other roles', async () => {
  const { load, stop } = await startHarness()
  try {
    const Dashboard = await load('/src/pages/admin/Dashboard.tsx')
    // The backend contract is require_organizer: organizers act alongside
    // admins, so the controls must render for the organizer too.
    const calls = mockSectionRoutes()
    const { html: organizerHtml } = await renderWithQueries({
      load,
      element: createElement(Dashboard.LevelOperationsSection, { eventId: EVENT_ID, role: 'organizer' }),
      queries: sectionQueries(),
      routerPath: '/admin/operations',
    })
    assert.ok(organizerHtml.includes('Four-level bootstrap'), 'the organizer sees the bootstrap panel')
    assert.ok(organizerHtml.includes('>Trigger auto-submit</button>'), 'the organizer sees the auto-submit trigger')
    assert.ok(organizerHtml.includes('Override lock'), 'the organizer sees the lock override control')

    // Participants and reviewers are 403 on this family: nothing renders and
    // no admin-levels request in this render (an SSR-tier artifact of
    // string rendering, not a behavioral guarantee - the client tier in
    // client/ covers real fetching).
    for (const role of ['participant', 'reviewer']) {
      const { html } = await renderWithQueries({
        load,
        element: createElement(Dashboard.LevelOperationsSection, { eventId: EVENT_ID, role }),
        queries: [],
        routerPath: '/admin/operations',
      })
      assert.equal(html, '', `the section must render nothing for role ${role}`)
    }
    assert.equal(calls.length, 3, 'only the three organizer prefetches reached the wire')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the step-up error envelope surfaces through the section error display', async () => {
  const { load, stop } = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const Dashboard = await load('/src/pages/admin/Dashboard.tsx')
    const { api } = await load('/src/lib/api.ts')
    globalThis.fetch = async (path) => {
      if (path === `/v1/admin/events/${EVENT_ID}/progress`) {
        return {
          ok: false,
          status: 403,
          headers: new Map(),
          json: async () => ({
            error: {
              code: 'ADMIN_STEP_UP_REQUIRED',
              message: 'Confirm your password to continue.',
              request_id: 'req-009',
              details: {},
            },
          }),
        }
      }
      return {
        ok: true,
        status: 200,
        headers: new Map(),
        json: async () => (path.endsWith('/live') ? livePayload() : challengesPayload()),
      }
    }
    const qc = new QueryClient({
      // retryOnMount: false keeps the observer from optimistically flipping
      // the cached error to pending+fetching, so the error banner renders.
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
    })
    await qc.prefetchQuery({ queryKey: ['admin-live', EVENT_ID], queryFn: () => api(`/v1/admin/events/${EVENT_ID}/live`) })
    await qc.prefetchQuery({ queryKey: ['admin-challenge-versions', EVENT_ID], queryFn: () => api(`/v1/admin/events/${EVENT_ID}/challenges`) })
    // The progress fetch rejects with the backend step-up envelope; the
    // query caches the error, which the section must surface.
    await qc.fetchQuery({ queryKey: ['admin-level-progress', EVENT_ID], queryFn: () => api(`/v1/admin/events/${EVENT_ID}/progress`) }).catch(() => undefined)

    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/operations'] },
          createElement(
            Routes,
            null,
            createElement(Route, {
              path: '/admin/operations',
              element: createElement(Dashboard.LevelOperationsSection, { eventId: EVENT_ID, role: 'admin' }),
            }),
          ),
        ),
      ),
    )
    assert.ok(hasText(html, 'code: ADMIN_STEP_UP_REQUIRED'), 'the step-up error code surfaces in the error banner')
    assert.ok(html.includes('Confirm your password to continue.'), 'the backend message surfaces')
    assert.ok(html.includes('Confirm identity for privileged operations'), 'the step-up panel is offered as the remedy')
    assert.ok(html.includes('id="rop-key"'), 'the other panels still render their controls')
    assert.ok(!html.includes('Team Marina'), 'no stale progress rows render while the matrix query errors')
  } finally {
    globalThis.fetch = savedFetch
    await stop()
  }
})

test('the operations POST controls call the real admin_levels endpoints and map step-up errors', async () => {
  const { load, stop } = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const Dashboard = await load('/src/pages/admin/Dashboard.tsx')
    const { needsStepUp, adminErrorText } = await load('/src/components/StepUp.tsx')
    const calls = []
    globalThis.fetch = async (path, init) => {
      calls.push({ path, method: init?.method ?? 'GET', body: init?.body })
      return { ok: true, status: 200, headers: new Map(), json: async () => ({ ok: true, created: 4, job_id: 'job-1234-abcd' }) }
    }

    const bootstrap = await Dashboard.postLevelBootstrap(EVENT_ID)
    assert.equal(bootstrap.created, 4)
    assert.equal(calls[0].path, `/v1/admin/events/${EVENT_ID}/levels/bootstrap`)
    assert.equal(calls[0].method, 'POST')

    await Dashboard.postAutoSubmitScan()
    assert.equal(calls[1].path, '/v1/admin/jobs/auto-submit')
    assert.equal(calls[1].method, 'POST')

    await Dashboard.postRepoOption(EVENT_ID, {
      option_key: 'marina',
      label: 'Marina clean tree',
      description: 'Clean baseline tree',
      challenge_version_id: 'cv-1',
    })
    assert.equal(calls[2].path, `/v1/admin/events/${EVENT_ID}/repo-options`)
    assert.deepEqual(JSON.parse(calls[2].body), {
      option_key: 'marina',
      label: 'Marina clean tree',
      description: 'Clean baseline tree',
      challenge_version_id: 'cv-1',
    })

    await Dashboard.postRepoLockOverride(TEAM_A, { option_key: 'harbor', reason: 'TEC-104 reassignment' })
    assert.equal(calls[3].path, `/v1/admin/teams/${TEAM_A}/repo-lock`)
    assert.deepEqual(JSON.parse(calls[3].body), { option_key: 'harbor', reason: 'TEC-104 reassignment' })

    // Step-up rejection: the same envelope class every control surfaces via
    // adminErrorText, with needsStepUp resetting the elevation window.
    globalThis.fetch = async () => ({
      ok: false,
      status: 403,
      headers: new Map(),
      json: async () => ({
        error: {
          code: 'ADMIN_STEP_UP_REQUIRED',
          message: 'Confirm your password to continue.',
          request_id: 'req-004',
          details: {},
        },
      }),
    })
    // NIT-28: assert the REAL predicate, not an empty matcher: the step-up
    // path throws the shared envelope class, recognized by needsStepUp, with
    // the backend's own message.
    await assert.rejects(
      Dashboard.postLevelBootstrap(EVENT_ID),
      (err) => needsStepUp(err) && err.serverMessage === 'Confirm your password to continue.',
      'bootstrap must reject with the step-up demand (ADMIN_STEP_UP_REQUIRED, backend message)',
    )
    try {
      await Dashboard.postRepoOption(EVENT_ID, { option_key: 'x', label: 'y', description: '', challenge_version_id: 'z' })
      assert.fail('the repo option control must reject on step-up')
    } catch (err) {
      assert.ok(needsStepUp(err), 'the error is recognized as a step-up demand')
      assert.ok(
        adminErrorText(err).includes('Confirm your password to continue.'),
        'the backend message surfaces through the shared error text helper',
      )
    }
  } finally {
    globalThis.fetch = savedFetch
    await stop()
  }
})

test('the console page mounts the operations section only once the session role is known', async () => {
  // While the session is still restoring (user null), the page must not
  // render the four-level controls nor fire their admin-levels requests;
  // the section stays fail-closed until useAuth supplies a role the backend
  // would accept. The events list is prefetched so the page renders past
  // its loading shell; the event id selection lands in an effect, so no
  // event-scoped section mounts during the server render.
  const { load, stop } = await startHarness()
  try {
    const Dashboard = (await load('/src/pages/admin/Dashboard.tsx')).default
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
    const { api } = await load('/src/lib/api.ts')
    const calls = mockFetch([
      {
        match: '/v1/admin/events',
        body: {
          events: [
            {
              id: EVENT_ID,
              slug: 'fall-back',
              name: 'Fall Back',
              status: 'live',
              starts_at: null,
              ends_at: null,
              timezone: 'Asia/Kolkata',
              max_participants: 50,
              max_teams: 12,
              rules_version: 1,
              config_version: 1,
            },
          ],
        },
      },
      ...sectionRoutes(),
    ])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    await qc.prefetchQuery({ queryKey: ['admin-events'], queryFn: () => api('/v1/admin/events') })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/operations'] },
          createElement(
            AuthProvider,
            null,
            createElement(
              SelectedEventProvider,
              null,
              createElement(Routes, null, createElement(Route, { path: '/admin/operations', element: createElement(Dashboard) })),
            ),
          ),
        ),
      ),
    )
    assert.ok(html.includes('Organizer console'), 'the console page renders')
    assert.ok(html.includes('Fall Back'), 'the prefetched event row renders')
    assert.ok(!html.includes('Four-level bootstrap'), 'the four-level controls stay hidden without a known role')
    assert.ok(!html.includes('Override lock'), 'no lock override control without a known role')
    assert.ok(!html.includes('Trigger auto-submit'), 'no auto-submit control without a known role')
    // Only the events list request in this render; no admin-levels
    // endpoint was touched for an unknown role (an SSR-tier artifact of
    // string rendering - the client tier in client/ covers real fetching).
    assert.equal(calls.length, 1, 'only the events list is requested while restoring')
    assert.equal(calls[0].path, '/v1/admin/events')
    assert.ok(!calls.some((c) => c.path.endsWith('/progress')), 'the progress matrix was not requested')
    assert.ok(!calls.some((c) => c.path.endsWith('/challenges')), 'the challenge version list was not requested')
    assert.ok(!calls.some((c) => c.path.endsWith('/live')), 'no event-scoped request fired before an event is selected')
    assert.ok(!calls.some((c) => c.path.includes('auto-submit')), 'no auto-submit POST left the browser')
  } finally {
    unmockFetch()
    await stop()
  }
})

test("query contract: the prefetched keys and URLs appear in the pages' real queryFns (PDF-MAJ-4)", async () => {
  // The SSR prefetch is test-owned; the fixtures above are aligned to the
  // component, and this pin reads the real source so future key/URL drift
  // fails here instead of rendering green from the prefetched cache.
  const src = await readFile(PAGE_SRC, 'utf8')
  assertQueryContract(
    src,
    [
      { key: "['admin-events']", url: "'/v1/admin/events'" },
      { key: "['admin-level-progress', eventId]", url: '/v1/admin/events/${eventId}/progress' },
      { key: "['admin-challenge-versions', eventId]", url: '/v1/admin/events/${eventId}/challenges' },
    ],
    'src/pages/admin/Dashboard.tsx',
  )
  const liveHookSrc = await readFile(LIVE_HOOK_SRC, 'utf8')
  assertQueryContract(
    liveHookSrc,
    [{ key: "['admin-live', eventId]", url: '/v1/admin/events/${eventId}/live' }],
    'src/admin/useAdminLive.ts',
  )
})
