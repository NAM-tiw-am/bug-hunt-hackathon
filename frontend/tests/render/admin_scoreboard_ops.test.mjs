// Render tests for the W4-D scoreboard rewire (pages/admin/Scoreboard.tsx):
// standings now come from the real leaderboard snapshots
// (GET /v1/leaderboard/{stage_id}) and the two event-day score operations are
// wired to their contracts in backend/app/routers/admin.py:
//   POST /v1/admin/adjustments (admin + step-up) and
//   POST /v1/admin/submissions/{id}/rescore (organizer/admin + step-up).
// Asserts the real GET wiring, the role and step-up gates that mirror the
// backend, the exact POST paths and bodies, the snapshot-refresh behavior on
// adjustment responses, the rescore error envelopes, and that no sample-store
// marker survives the rewire.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literals and request-URL
// fragments read from the page source) so key/URL drift fails this suite
// (PDF-MAJ-4). Real fetching and event-driven flows are covered by the
// client tier in tests/render/client/.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, hasText, plainText, assertQueryContract, assert } from './harness.mjs'

const EVENT_ID = '11111111-1111-4111-8111-111111111111'
const STAGE_MAIN = '33333333-3333-4333-8333-333333333333'
const STAGE_L2 = '77777777-7777-4777-8777-777777777777'
const TEAM_A = '22222222-2222-4222-8222-222222222222'
const TEAM_B = '88888888-8888-4888-8888-888888888888'
const SUBMISSION_ID = '99999999-9999-4999-8999-999999999999'

const PAGE_SRC = fileURLToPath(new URL('../../src/pages/admin/Scoreboard.tsx', import.meta.url))
const LIVE_HOOK_SRC = fileURLToPath(new URL('../../src/admin/useAdminLive.ts', import.meta.url))
// Issue #106: the shared events-list query lives in the SelectedEvent
// provider now, so its contract is pinned against the provider source.
const SELECTED_EVENT_SRC = fileURLToPath(new URL('../../src/admin/SelectedEvent.tsx', import.meta.url))

// MIN-26: zero-request claims in a string render describe an artifact, not
// a behavioral contract (no effects run server-side); the client tier in
// tests/render/client/ is the tier where real fetching is exercised.
const SSR_ZERO_REQUESTS_NOTE =
  'SSR tier: zero requests is an artifact of string rendering (no effects run), not a behavioral guarantee - the client tier in client/ covers real fetching'


function livePayload() {
  const stage = (id, name, kind, ordinal, status, results_published_at) => ({
    id,
    name,
    kind,
    ordinal,
    status,
    starts_at: null,
    ends_at: null,
    results_published_at,
    config: {},
  })
  return {
    teams: 2,
    participants_online_estimate: 3,
    submission_counts: { received: 3, matched_auto: 1 },
    job_queue: { oldest_queued_age_s: 0, dead_letters: 0 },
    review_backlog: 1,
    stages: [
      stage(STAGE_MAIN, 'Main round', 'main', 1, 'released', '2026-12-06T12:05:00Z'),
      stage(STAGE_L2, 'Level 2: Trace the Cross-File Defect', 'level', 2, 'active', null),
    ],
    health: { database_app: 'up', database_gt: 'up', clock: null },
    kill_switches: {},
  }
}

function teamsPayload() {
  return {
    teams: [
      { id: TEAM_A, name: 'Team Marina', member_count: 2 },
      { id: TEAM_B, name: 'Team Harbor', member_count: 1 },
    ],
  }
}

function leaderboardPayload() {
  return {
    visible: true,
    version: 3,
    snapshot: {
      stage_id: STAGE_MAIN,
      event_id: EVENT_ID,
      rows: [
        { rank: 1, team_id: TEAM_A, team_name: 'Team Marina', score: 150.5, invalid_reports: 1, last_accepted_at: '2026-12-06T11:40:00Z' },
        { rank: 2, team_id: TEAM_B, team_name: 'Team Harbor', score: 96, invalid_reports: 0, last_accepted_at: null },
      ],
      generated_at: '2026-12-06T12:06:00Z',
    },
    generated_at: '2026-12-06T12:06:00Z',
  }
}

function emptyLeaderboardPayload() {
  return { visible: true, snapshot: null, message: 'No results published yet.' }
}

function scoreboardRoutes() {
  return [
    { match: `/v1/admin/events/${EVENT_ID}/live`, body: livePayload() },
    { match: `/v1/admin/events/${EVENT_ID}/teams`, body: teamsPayload() },
    { match: `/v1/leaderboard/${STAGE_MAIN}`, body: leaderboardPayload() },
  ]
}

test('the standings section renders the real leaderboard snapshot for the selected stage', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const calls = mockFetch(scoreboardRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.SnapshotSection, { eventId: EVENT_ID }),
      queries: [
        { key: ['admin-live', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/live` },
        { key: ['admin-leaderboard', STAGE_MAIN], path: `/v1/leaderboard/${STAGE_MAIN}` },
      ],
      routerPath: '/admin/scoreboard',
    })

    // Rows from the leaderboard snapshot payload.
    assert.ok(html.includes('Team Marina'), 'the first ranked team renders')
    assert.ok(html.includes('Team Harbor'), 'the second ranked team renders')
    assert.ok(hasText(html, '150.5'), 'the snapshot score renders')
    assert.ok(hasText(html, '96'), 'the second score renders')
    assert.ok(html.includes('Invalid reports'), 'the invalid reports column renders')
    assert.ok(/v<!--\s*-->3/.test(html), 'the snapshot version chip renders')
    assert.ok(html.includes('Snapshot generated'), 'the snapshot generation note renders')
    assert.ok(html.includes('Main round') && html.includes('released'), 'the stage select lists the real stage with its status')
    assert.ok(html.includes('results published'), 'the publication state renders for the published stage')
    assert.ok(html.includes('auto-refresh 15s'), 'the polling cadence is labeled')

    // No demo-store markers survive the rewire.
    assert.ok(!html.includes('local sample store'), 'no sample-store disclaimer may render')
    assert.ok(!html.includes('Segfault Saints'), 'no seeded fake team may render')

    assert.equal(calls.length, 2)
    assert.deepEqual(
      calls.map((c) => c.path).sort(),
      [`/v1/admin/events/${EVENT_ID}/live`, `/v1/leaderboard/${STAGE_MAIN}`].sort(),
    )
    assert.ok(calls.every((c) => c.method === 'GET'))
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the standings section shows the server message when no snapshot is published', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    mockFetch([
      { match: `/v1/admin/events/${EVENT_ID}/live`, body: livePayload() },
      { match: `/v1/leaderboard/${STAGE_MAIN}`, body: emptyLeaderboardPayload() },
    ])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.SnapshotSection, { eventId: EVENT_ID }),
      queries: [
        { key: ['admin-live', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/live` },
        { key: ['admin-leaderboard', STAGE_MAIN], path: `/v1/leaderboard/${STAGE_MAIN}` },
      ],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(html.includes('No results published yet'), 'the server message renders verbatim')
    assert.ok(!html.includes('Team Marina'), 'no team rows render without a snapshot')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the adjustment section mirrors the admin + step-up contract', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const calls = mockFetch(scoreboardRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.AdjustmentSection, { eventId: EVENT_ID, role: 'admin' }),
      queries: [
        { key: ['admin-live', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/live` },
        { key: ['admin-teams', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/teams` },
      ],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(html.includes('Manual score adjustment'), 'the adjustment panel renders for the admin')
    assert.ok(html.includes('reason code MANUAL'), 'the ledger reason code is stated')
    assert.ok(html.includes('at most 10000 points'), 'the magnitude bound is stated')
    assert.ok(html.includes('step-up required'), 'the step-up gate hint renders')
    assert.ok(html.includes('Confirm identity for privileged operations'), 'the step-up panel renders')
    assert.ok(html.includes('id="adj-stage"'), 'the stage select renders')
    assert.ok(html.includes('id="adj-team"'), 'the team select renders')
    assert.ok(html.includes('id="adj-points"'), 'the points input renders')
    assert.ok(html.includes('id="adj-reason"'), 'the reason input renders')
    assert.ok(html.includes('>Append adjustment</button>'), 'the confirm-gated append control renders')
    assert.ok(html.includes(`value="${STAGE_MAIN}"`), 'the stage select defaults to the first stage')
    assert.ok(html.includes(`value="${TEAM_A}"`), 'the team select defaults to the first team')
    assert.ok(html.includes(`value="${TEAM_B}"`), 'the team options come from the teams endpoint')
    assert.ok(hasText(html, '2 members'), 'the team option label includes the member count')

    // The organizer is monitor-only on adjustments: no form, no step-up offer.
    const { html: organizerHtml } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.AdjustmentSection, { eventId: EVENT_ID, role: 'organizer' }),
      queries: [],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(
      organizerHtml.includes('Manual adjustments are administrator-only'),
      'the organizer sees the administrator-only note',
    )
    assert.ok(!organizerHtml.includes('id="adj-points"'), 'no points input for the organizer')
    assert.ok(!organizerHtml.includes('id="stepup-pw"'), 'no step-up panel for the organizer')
    assert.equal(
      calls.length,
      2,
      'the organizer view fires no extra request in this render. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the rescore section mirrors the organizer-or-admin + step-up contract', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const calls = mockFetch(scoreboardRoutes())
    // Organizer AND admin may request a rescore (step_up_verified accepts both).
    const { html } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.RescoreSection, { eventId: EVENT_ID, role: 'organizer' }),
      queries: [],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(html.includes('Supported rescore'), 'the rescore panel renders for the organizer')
    assert.ok(html.includes('terminal bug report'), 'the eligibility copy renders')
    assert.ok(html.includes('id="rescore-sub"'), 'the submission id input renders')
    assert.ok(html.includes('id="rescore-reason"'), 'the reason input renders')
    assert.ok(html.includes('>Queue rescore</button>'), 'the confirm-gated rescore control renders')
    assert.ok(html.includes('step-up required'), 'the step-up gate hint renders')

    const { html: adminHtml } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.RescoreSection, { eventId: EVENT_ID, role: 'admin' }),
      queries: [],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(adminHtml.includes('Supported rescore'), 'the rescore panel renders for the admin too')

    // Other roles are told the requirement and fire nothing.
    const { html: participantHtml } = await renderWithQueries({
      load,
      element: createElement(Scoreboard.RescoreSection, { eventId: EVENT_ID, role: 'participant' }),
      queries: [],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(
      participantHtml.includes('require an organizer or administrator session'),
      'the participant sees the role requirement note',
    )
    assert.ok(!participantHtml.includes('id="rescore-sub"'), 'no submission input for the participant')
    assert.equal(
      calls.length,
      0,
      'the rescore section fires no read in this render. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the score operations POST the real endpoints with the documented bodies and map the error envelopes', async () => {
  const { load, stop } = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const { needsStepUp, adminErrorText } = await load('/src/components/StepUp.tsx')
    const calls = []
    globalThis.fetch = async (path, init) => {
      calls.push({ path, method: init?.method ?? 'GET', body: init?.body, status: 200 })
      if (path === '/v1/admin/adjustments') {
        return { ok: true, status: 200, headers: new Map(), json: async () => ({ ok: true, snapshot_refresh_queued: true }) }
      }
      return { ok: true, status: 202, headers: new Map(), json: async () => ({ ok: true, submission_id: SUBMISSION_ID }) }
    }

    const res = await Scoreboard.postManualAdjustment({
      stage_id: STAGE_MAIN,
      team_id: TEAM_A,
      points: -12.5,
      reason: 'TEC-104 double-counted repair on the published board',
    })
    assert.equal(calls[0].path, '/v1/admin/adjustments')
    assert.equal(calls[0].method, 'POST')
    assert.deepEqual(JSON.parse(calls[0].body), {
      stage_id: STAGE_MAIN,
      team_id: TEAM_A,
      points: -12.5,
      reason: 'TEC-104 double-counted repair on the published board',
    })
    assert.equal(res.snapshot_refresh_queued, true, 'the adjustment response carries the snapshot refresh flag')

    const rescore = await Scoreboard.postRescore(SUBMISSION_ID, 'REM-007 replay after ground-truth correction')
    assert.equal(calls[1].path, `/v1/admin/submissions/${SUBMISSION_ID}/rescore`)
    assert.equal(calls[1].method, 'POST')
    assert.deepEqual(JSON.parse(calls[1].body), { reason: 'REM-007 replay after ground-truth correction' })
    assert.equal(rescore.submission_id, SUBMISSION_ID, 'the 202 response echoes the submission id')

    // Step-up rejection surfaces through the shared helpers.
    globalThis.fetch = async () => ({
      ok: false,
      status: 403,
      headers: new Map(),
      json: async () => ({
        error: { code: 'ADMIN_STEP_UP_REQUIRED', message: 'Confirm your password to continue.', request_id: 'req-3', details: {} },
      }),
    })
    try {
      await Scoreboard.postManualAdjustment({ stage_id: STAGE_MAIN, team_id: TEAM_A, points: 5, reason: 'step-up check' })
      assert.fail('the adjustment control must reject on step-up')
    } catch (err) {
      assert.ok(needsStepUp(err), 'the error is recognized as a step-up demand')
    }

    // RESCORE_NOT_AVAILABLE carries the blocking state in details.
    globalThis.fetch = async () => ({
      ok: false,
      status: 409,
      headers: new Map(),
      json: async () => ({
        error: {
          code: 'RESCORE_NOT_AVAILABLE',
          message: 'This submission is not in a rescoreable state.',
          request_id: 'req-4',
          details: { status: 'received' },
        },
      }),
    })
    try {
      await Scoreboard.postRescore(SUBMISSION_ID, 'not available check')
      assert.fail('the rescore control must reject when the submission is not rescoreable')
    } catch (err) {
      assert.ok(adminErrorText(err).includes('received'), 'the blocking submission state surfaces from the envelope')
      assert.ok(adminErrorText(err).includes('This submission is not in a rescoreable state.'), 'the backend message surfaces')
    }
  } finally {
    globalThis.fetch = savedFetch
    await stop()
  }
})

test('the adjustment response drives the snapshot refresh notice', async () => {
  // The apply path cannot be clicked in a string render, so the source pin
  // stays: the component consumes snapshot_refresh_queued from the adjustment
  // response and explains both outcomes. PDF-MIN-27: the pin anchors on the
  // stable semantic fragments (the response flag and the "snapshot refresh"
  // phrasing) instead of full sentences copied from the source; the REAL
  // trigger is asserted from the DOM in the client tier
  // (tests/render/client/scoreboard_adjustment_flow.test.mjs), where the
  // adjustment POST answers snapshot_refresh_queued true/false and the notice
  // must render the matching outcome.
  const src = await readFile(PAGE_SRC, 'utf8')
  assert.ok(src.includes('res.snapshot_refresh_queued'), 'the adjustment response flag is consumed')
  assert.match(
    src,
    /A public snapshot refresh was queued/i,
    'the queued refresh outcome is explained (stable fragment; exact copy asserted in the client tier)',
  )
  assert.match(
    src,
    /no public snapshot refresh was needed/i,
    'the unpublished stage outcome is explained (stable fragment; exact copy asserted in the client tier)',
  )
})

test('the scoreboard page mounts fail-closed until the event is known', async () => {
  const { load, stop } = await startHarness()
  try {
    const AdminScoreboard = (await load('/src/pages/admin/Scoreboard.tsx')).default
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
    const calls = mockFetch([
      ...scoreboardRoutes(),
      {
        match: '/v1/admin/events',
        body: {
          events: [
            { id: EVENT_ID, slug: 'fall-back', name: 'Fall Back 2026', status: 'live', starts_at: null, ends_at: null, timezone: 'Asia/Kolkata', max_participants: 120, max_teams: 30, rules_version: 1, config_version: 1 },
          ],
        },
      },
    ])
    const { html } = await renderWithQueries({
      load,
      element: createElement(AuthProvider, null, createElement(SelectedEventProvider, null, createElement(AdminScoreboard))),
      queries: [{ key: ['admin-events'], path: '/v1/admin/events' }],
      routerPath: '/admin/scoreboard',
    })
    assert.ok(html.includes('Scoreboard'), 'the page heading renders')
    assert.ok(html.includes('Select event'), 'the event picker renders')
    assert.ok(!html.includes('Team Marina'), 'no standings render before an event is selected')
    assert.ok(!html.includes('id="adj-points"'), 'no adjustment form renders before an event is selected')
    assert.equal(calls.length, 1, 'only the events list is requested')
    assert.equal(calls[0].path, '/v1/admin/events')
  } finally {
    unmockFetch()
    await stop()
  }
})

test("query contract: the prefetched keys and URLs appear in the pages' real queryFns (PDF-MAJ-4)", async () => {
  // The SSR prefetch is test-owned; the fixtures above are aligned to the
  // component, and this pin reads the real source so future key/URL drift
  // fails here instead of rendering green from the prefetched cache.
  const pageSrc = await readFile(PAGE_SRC, 'utf8')
  assertQueryContract(
    pageSrc,
    [
      { key: "['admin-leaderboard', selectedStageId]", url: '/v1/leaderboard/${selectedStageId}' },
      { key: "['admin-teams', eventId]", url: '/v1/admin/events/${eventId}/teams' },
    ],
    'src/pages/admin/Scoreboard.tsx',
  )
  // The events list moved to the SelectedEvent provider (issue #106); the
  // pin moves with the key instead of being deleted.
  const selectedEventSrc = await readFile(SELECTED_EVENT_SRC, 'utf8')
  assertQueryContract(
    selectedEventSrc,
    [{ key: "['admin-events']", url: "'/v1/admin/events'" }],
    'src/admin/SelectedEvent.tsx',
  )
  const liveHookSrc = await readFile(LIVE_HOOK_SRC, 'utf8')
  assertQueryContract(
    liveHookSrc,
    [{ key: "['admin-live', eventId]", url: '/v1/admin/events/${eventId}/live' }],
    'src/admin/useAdminLive.ts',
  )
})


test('the standings section renders the error envelope (role=alert) when the leaderboard fetch fails with 500', async () => {
  // PDF-MIN-29: the leaderboard failure path — a 500 error envelope must
  // surface through the section's ErrorBanner (role="alert" exists on
  // ErrorBanner in src/ui/components.tsx, verified) with the server's code
  // and message, instead of rendering stale or partial standings.
  const { load, stop } = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const { api } = await load('/src/lib/api.ts')
    globalThis.fetch = async () => ({
      ok: false,
      status: 500,
      headers: new Map(),
      json: async () => ({
        error: { code: 'LEADERBOARD_DOWN', message: 'The leaderboard is temporarily unavailable.', request_id: 'req-lb-500', details: {} },
      }),
    })
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
    })
    await qc.prefetchQuery({ queryKey: ['admin-live', EVENT_ID], queryFn: () => api(`/v1/admin/events/${EVENT_ID}/live`) })
    await qc.fetchQuery({ queryKey: ['admin-leaderboard', STAGE_MAIN], queryFn: () => api(`/v1/leaderboard/${STAGE_MAIN}`) }).catch(() => undefined)
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/scoreboard'] },
          createElement(Routes, null, createElement(Route, { path: '/admin/scoreboard', element: createElement(Scoreboard.SnapshotSection, { eventId: EVENT_ID }) })),
        ),
      ),
    )
    const text = plainText(html)
    assert.ok(html.includes('role="alert"'), 'the error banner renders with role="alert"')
    assert.ok(text.includes('The leaderboard is temporarily unavailable.'), 'the server message surfaces verbatim')
    assert.ok(text.includes('code: LEADERBOARD_DOWN'), 'the server error code surfaces')
    assert.ok(!text.includes('Team Marina'), 'no standings rows render on a failed load')
    assert.ok(html.includes('>Retry</button>'), 'the retry control renders')
  } finally {
    globalThis.fetch = savedFetch
    await stop()
  }
})
