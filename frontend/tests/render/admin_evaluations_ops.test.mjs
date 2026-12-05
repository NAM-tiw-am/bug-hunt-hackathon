// Render tests for the W4-D evaluations rewire (pages/admin/Evaluations.tsx)
// and the event-config page decision (merged with main's admin-panel pass):
//
//   - The old page edited fake rounds, evaluations, questions and repositories
//     in the local demo store. No backend endpoints exist for those objects,
//     so they are removed rather than faked; what renders instead is the real
//     evaluation state: the review queue (GET /v1/review/queue, monitor view
//     per the review.view role-matrix action) and the stage pipeline state
//     (GET /v1/admin/events/{id}/live).
//   - /admin/event-config serves the real-API Setup page (main's admin-panel
//     rewiring, PR #104). The mock twin EventConfig.tsx is deleted and nothing
//     may reference it; PR #97's branch-local deletion of Setup.tsx was
//     superseded when main made Setup the routed real page.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literals and request-URL
// fragments read from the page source) so key/URL drift fails this suite
// (PDF-MAJ-4). Real fetching and event-driven flows are covered by the
// client tier in tests/render/client/.

import { test } from 'node:test'
import { readFile, readdir } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { createElement } from 'react'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, hasText, grepSrc, assertQueryContract, assert } from './harness.mjs'

const SRC_ROOT = fileURLToPath(new URL('../../src', import.meta.url))
// REM-002 split: admin routes live in the STAFF artifact (StaffApp.tsx).
const APP_SRC = join(SRC_ROOT, 'StaffApp.tsx')
const PAGE_SRC = join(SRC_ROOT, 'pages/admin/Evaluations.tsx')
const LIVE_HOOK_SRC = join(SRC_ROOT, 'admin/useAdminLive.ts')
// Issue #106: the shared events-list query lives in the SelectedEvent
// provider now, so its contract is pinned against the provider source.
const SELECTED_EVENT_SRC = join(SRC_ROOT, 'admin/SelectedEvent.tsx')

// MIN-26: zero-request claims in a string render describe an artifact, not
// a behavioral contract (no effects run server-side); the client tier in
// tests/render/client/ is the tier where real fetching is exercised.
const SSR_ZERO_REQUESTS_NOTE =
  'SSR tier: zero requests is an artifact of string rendering (no effects run), not a behavioral guarantee - the client tier in client/ covers real fetching'

const EVENT_ID = '11111111-1111-4111-8111-111111111111'
const STAGE_MAIN = '33333333-3333-4333-8333-333333333333'
const SUBMISSION_A = '99999999-9999-4999-8999-999999999999'


function queuePayload() {
  return {
    items: [
      {
        review_item_id: 'ri-1',
        submission_id: SUBMISSION_A,
        kind: 'bug_report',
        title: 'Off-by-one in marina mooring fee',
        file_path: 'src/marina/fees.py',
        line_range: [42, 45],
        category: 'logic',
        received_at: '2026-12-06T10:12:00Z',
        priority: 2,
        status: 'open',
        claimed_by_me: false,
      },
      {
        review_item_id: 'ri-2',
        submission_id: '88888888-8888-4888-8888-888888888888',
        kind: 'bug_report',
        title: 'Unvalidated harbor webhook signature',
        file_path: 'src/harbor/webhook.py',
        line_range: [10, null],
        category: 'authentication_authorization',
        received_at: '2026-12-06T10:31:00Z',
        priority: 1,
        status: 'claimed',
        claimed_by_me: false,
      },
    ],
    next_cursor: null,
    total: 2,
  }
}

function livePayload() {
  return {
    teams: 2,
    participants_online_estimate: 3,
    submission_counts: { received: 4, matched_auto: 2, duplicate: 1 },
    job_queue: { oldest_queued_age_s: 3, dead_letters: 0 },
    review_backlog: 2,
    stages: [
      {
        id: STAGE_MAIN,
        name: 'Main round',
        kind: 'main',
        ordinal: 1,
        status: 'evaluating',
        starts_at: null,
        ends_at: null,
        results_published_at: null,
        config: {},
      },
    ],
    health: { database_app: 'up', database_gt: 'up', clock: null },
    kill_switches: {},
  }
}


test('the review queue section renders the real queue as a monitor view for organizers', async () => {
  const { load, stop } = await startHarness()
  try {
    const Evaluations = await load('/src/pages/admin/Evaluations.tsx')
    const calls = mockFetch([{ match: '/v1/review/queue?limit=50', body: queuePayload() }])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Evaluations.ReviewQueueSection, { role: 'organizer' }),
      queries: [{ key: ['admin-review-queue', '', null], path: '/v1/review/queue?limit=50' }],
      routerPath: '/admin/evaluations',
    })

    // Real rows from GET /v1/review/queue.
    assert.ok(html.includes('Review queue'), 'the queue panel heading renders')
    assert.ok(html.includes('Off-by-one in marina mooring fee'), 'the first item title renders')
    assert.ok(html.includes('Unvalidated harbor webhook signature'), 'the second item title renders')
    assert.ok(html.includes(SUBMISSION_A), 'the submission id renders (feeds the rescore operation)')
    assert.ok(html.includes('src/marina/fees.py'), 'the file path renders')
    assert.ok(html.includes('src/marina/fees.py<!-- -->:42'), 'the line range renders after the file path')
    assert.ok(html.includes('authentication_authorization'), 'the raw category renders')
    assert.ok(html.includes('claimed'), 'the claimed status renders')
    assert.ok(hasText(html, 'Showing 2 of 2'), 'the server total renders')
    assert.ok(html.includes('auto-refresh 15s'), 'the polling cadence is labeled')

    // Monitor view: no claim or decision controls on the organizer desk.
    assert.ok(html.includes('reviewer console'), 'the copy points reviewers at their console')
    assert.ok(!html.includes('>Claim</button>'), 'no claim control may render on the monitor view')
    assert.ok(!html.includes('>Decide</button>'), 'no decision control may render on the monitor view')

    // No demo-store markers or fake authoring tabs survive the rewire.
    assert.ok(!html.includes('Sample local store'), 'no sample-store disclaimer may render')
    assert.ok(!html.includes('New evaluation'), 'the fake evaluation authoring button must not render')
    assert.ok(!html.includes('New question'), 'the fake question authoring button must not render')
    assert.ok(!html.includes('Add repository'), 'the fake repository authoring button must not render')

    assert.equal(calls.length, 1)
    assert.equal(calls[0].path, '/v1/review/queue?limit=50')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the review queue renders for admins and stays hidden for roles the role matrix rejects', async () => {
  const { load, stop } = await startHarness()
  try {
    const Evaluations = await load('/src/pages/admin/Evaluations.tsx')
    const calls = mockFetch([{ match: '/v1/review/queue?limit=50', body: queuePayload() }])
    // review.view allows reviewer, organizer and admin; the admin route guard
    // admits organizer and admin, and the admin sees the same monitor view.
    const { html } = await renderWithQueries({
      load,
      element: createElement(Evaluations.ReviewQueueSection, { role: 'admin' }),
      queries: [{ key: ['admin-review-queue', '', null], path: '/v1/review/queue?limit=50' }],
      routerPath: '/admin/evaluations',
    })
    assert.ok(html.includes('Off-by-one in marina mooring fee'), 'the admin sees the queue rows')

    // Participants cannot read the queue: nothing renders, nothing is fetched.
    const { html: participantHtml } = await renderWithQueries({
      load,
      element: createElement(Evaluations.ReviewQueueSection, { role: 'participant' }),
      queries: [],
      routerPath: '/admin/evaluations',
    })
    assert.equal(participantHtml, '', 'the queue section must render nothing for a participant')
    assert.equal(
      calls.length,
      1,
      'no extra queue request in this render. '
        + SSR_ZERO_REQUESTS_NOTE,
    )
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the pipeline section renders the real submission counts, backlog and stage state', async () => {
  const { load, stop } = await startHarness()
  try {
    const Evaluations = await load('/src/pages/admin/Evaluations.tsx')
    const calls = mockFetch([{ match: `/v1/admin/events/${EVENT_ID}/live`, body: livePayload() }])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Evaluations.PipelineSection, { eventId: EVENT_ID }),
      queries: [{ key: ['admin-live', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/live` }],
      routerPath: '/admin/evaluations',
    })
    assert.ok(html.includes('Evaluation pipeline'), 'the pipeline panel heading renders')
    assert.ok(hasText(html, 'Review backlog'), 'the review backlog tile renders')
    assert.ok(html.includes('matched auto'), 'the matched_auto count renders humanized')
    assert.ok(html.includes('received'), 'the received count renders')
    assert.ok(html.includes('duplicate'), 'the duplicate count renders')
    assert.ok(html.includes('Main round'), 'the stage rows render')
    assert.ok(html.includes('evaluating'), 'the stage status renders')
    assert.ok(html.includes('unpublished'), 'the publication state renders')
    assert.equal(calls.length, 1)
    assert.equal(calls[0].path, `/v1/admin/events/${EVENT_ID}/live`)
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the evaluations page mounts fail-closed until the session role and event are known', async () => {
  const { load, stop } = await startHarness()
  try {
    const AdminEvaluations = (await load('/src/pages/admin/Evaluations.tsx')).default
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
    const calls = mockFetch([
      { match: '/v1/review/queue?limit=50', body: queuePayload() },
      { match: `/v1/admin/events/${EVENT_ID}/live`, body: livePayload() },
      {
        match: '/v1/admin/events?limit=200',
        body: {
          events: [
            { id: EVENT_ID, slug: 'fall-back', name: 'Fall Back 2026', status: 'live', starts_at: null, ends_at: null, timezone: 'Asia/Kolkata', max_participants: 120, max_teams: 30, rules_version: 1, config_version: 1 },
          ],
        },
      },
    ])
    const { html } = await renderWithQueries({
      load,
      element: createElement(SelectedEventProvider, null, createElement(AuthProvider, null, createElement(AdminEvaluations))),
      queries: [{ key: ['admin-events'], path: '/v1/admin/events?limit=200' }],
      routerPath: '/admin/evaluations',
    })
    assert.ok(html.includes('Evaluations'), 'the page heading renders')
    assert.ok(html.includes('Select event'), 'the event picker renders')
    assert.ok(!html.includes('Off-by-one in marina mooring fee'), 'no queue rows render before the role is known')
    assert.ok(!html.includes('aria-label="Filter queue by status"'), 'the queue panel controls stay hidden without a known role')
    assert.equal(calls.length, 1, 'only the events list is requested')
    assert.equal(calls[0].path, '/v1/admin/events?limit=200')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the mock EventConfig twin is removed and Setup serves event-config', async () => {
  // After merging main's admin-panel pass, /admin/event-config serves the
  // real-API Setup page; the mock twin EventConfig.tsx must stay deleted and
  // nothing may reference it.
  assert.ok(existsSync(join(SRC_ROOT, 'pages/admin/Setup.tsx')), 'the real Setup page is routed and must exist')
  assert.ok(!existsSync(join(SRC_ROOT, 'pages/admin/EventConfig.tsx')), 'the mock EventConfig twin must be deleted')
  const refs = await grepSrc(['admin/EventConfig', 'AdminEventConfig'])
  assert.deepEqual(refs, [], 'no source file may reference the removed EventConfig twin')
  const appSrc = await readFile(APP_SRC, 'utf8')
  assert.ok(appSrc.includes("path=\"event-config\" element={<AdminSetup />}"), 'StaffApp.tsx must route event-config to the real Setup page')
  assert.ok(!appSrc.includes('/admin/setup'), 'StaffApp.tsx must not route a legacy /admin/setup path (event-config is the route)')
})

test('the rewired pages no longer import the demo store', async () => {
  const hits = await grepSrc(["from '../../admin/store'"])
  const offenders = hits.filter((h) => /pages\/admin\/(Malpractice|Scoreboard|Evaluations)\.tsx/.test(h))
  assert.deepEqual(
    offenders,
    [],
    'Malpractice, Scoreboard and Evaluations must not import the demo store',
  )
})

test("query contract: the prefetched keys and URLs appear in the pages' real queryFns (PDF-MAJ-4)", async () => {
  // The SSR prefetch is test-owned; the fixtures above are aligned to the
  // component (the monitor view fetches /v1/review/queue?limit=50, matching
  // QUEUE_PAGE_SIZE), and this pin reads the real source so future key/URL
  // drift fails here instead of rendering green from the prefetched cache.
  const src = await readFile(PAGE_SRC, 'utf8')
  assertQueryContract(
    src,
    [
      { key: "['admin-review-queue', statusFilter, cursor]", url: '`/v1/review/queue?${params.toString()}`' },
      { key: "params.set('limit', String(QUEUE_PAGE_SIZE))" },
    ],
    'src/pages/admin/Evaluations.tsx',
  )
  // The events list moved to the SelectedEvent provider (issue #106); the
  // pin moves with the key instead of being deleted.
  const selectedEventSrc = await readFile(SELECTED_EVENT_SRC, 'utf8')
  assertQueryContract(
    selectedEventSrc,
    [{ key: "['admin-events']", url: '/v1/admin/events?' }],
    'src/admin/SelectedEvent.tsx',
  )
  const liveHookSrc = await readFile(LIVE_HOOK_SRC, 'utf8')
  assertQueryContract(
    liveHookSrc,
    [{ key: "['admin-live', eventId]", url: '/v1/admin/events/${eventId}/live' }],
    'src/admin/useAdminLive.ts',
  )
})
