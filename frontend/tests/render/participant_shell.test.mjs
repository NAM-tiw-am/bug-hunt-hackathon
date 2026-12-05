// Render tests for the participant console shell (looksWant round): the
// arena-shaped application shell (top bar, sidebar, content region) rebuilt
// in src/components/chrome.tsx on top of the SAME five standing routes.
//
// SSR tier: the shell's server-derived pieces are asserted from prefetched
// queries - team identity, event status chip, level chip, progression list,
// and the resume-target "Current level" entry. The countdown itself is
// time-dependent: under renderToString no effects run and no server-clock
// offset exists, so the shell must render its explicit "Syncing clock"
// waiting state instead of guessing a client-authoritative time.
//
// Demo-data fence: nothing in this suite fabricates arena content; every
// fixture mirrors the real /v1 payload shapes the shell consumes.

import { test } from 'node:test'
import { createElement } from 'react'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, authValue, exposedAuthContext, clearExposedAuthContext, hasText, assert } from './harness.mjs'

const USER = {
  id: '44444444-4444-4444-8444-444444444444',
  email: 'p1.team1@example.com',
  name: 'Asha Verma',
  role: 'participant',
}

const LEVELS = {
  levels: [
    {
      level_no: 1,
      name: 'Recon',
      stage_id: '11111111-1111-1111-1111-111111111111',
      status: 'ended',
      starts_at: '2026-12-06T08:00:00Z',
      ends_at: '2026-12-06T08:40:00Z',
      ends_at_effective: '2026-12-06T08:40:00Z',
      grace_seconds: 60,
      max_points: 100,
      gate_allowed: true,
      gate_reason: '',
      participant_status: 'submitted',
    },
    {
      level_no: 2,
      name: 'Patch',
      stage_id: '22222222-2222-2222-2222-222222222222',
      status: 'active',
      starts_at: '2026-12-06T08:50:00Z',
      ends_at: '2026-12-06T09:30:00Z',
      ends_at_effective: '2026-12-06T09:30:00Z',
      grace_seconds: 60,
      max_points: 100,
      gate_allowed: true,
      gate_reason: '',
      participant_status: 'in_progress',
    },
    {
      level_no: 3,
      name: 'Harden',
      stage_id: '33333333-3333-3333-3333-333333333333',
      status: 'sealed',
      starts_at: null,
      ends_at: null,
      ends_at_effective: null,
      grace_seconds: 60,
      max_points: 100,
      gate_allowed: false,
      gate_reason: 'Finish the previous level to continue',
      participant_status: 'locked',
    },
  ],
  pointer: { level_no: 2, node: 'exec' },
}

const PROGRESS = {
  pointer: { level_no: 2, node: 'exec' },
  levels: [],
  teammates: [],
  repo_option: null,
}

const TEAM = {
  team_id: '22222222-2222-4222-8222-222222222222',
  team_name: 'Team Lambda',
  event_id: 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee',
  is_lead: false,
  repo_option: null,
  members: [],
}

const STATE_ACTIVE = {
  server_time: '2026-12-06T09:00:00Z',
  round: {
    id: '22222222-2222-2222-2222-222222222222',
    name: 'Patch',
    kind: 'level',
    status: 'active',
    event_status: 'active',
    starts_at: '2026-12-06T08:50:00Z',
    ends_at_effective: '2026-12-06T09:30:00Z',
    grace_seconds: 60,
    paused: false,
  },
  announcements_version: 1,
  leaderboard_version: 0,
  leaderboard_visibility: 'visible',
}

/** Prefetch set matching the shell's own query keys and paths. */
const SHELL_QUERIES = [
  { key: ['levels'], path: '/v1/levels' },
  { key: ['progress'], path: '/v1/progress' },
  { key: ['team'], path: '/v1/team' },
  { key: ['state'], path: '/v1/state' },
]

const SHELL_ROUTES = [
  { match: '/v1/levels', body: LEVELS },
  { match: '/v1/progress', body: PROGRESS },
  { match: '/v1/team', body: TEAM },
  { match: '/v1/state', body: STATE_ACTIVE },
]

async function renderShell(load, { area = '/app', routes = SHELL_ROUTES, queries = SHELL_QUERIES, path = '/dashboard' } = {}) {
  const { ConsoleShell } = await load('/src/components/chrome.tsx')
  const ctx = exposedAuthContext()
  const { html } = await renderWithQueries({
    load,
    element: createElement(
      ctx.Provider,
      { value: authValue(USER) },
      createElement(ConsoleShell, { area }, createElement('div', null, 'CONTENT')),
    ),
    queries,
    routerPath: path,
  })
  return html
}

test('shell renders the arena-shaped top bar with server-derived identity, status, and countdown', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    mockFetch(SHELL_ROUTES)
    const html = await renderShell(load)
    // Top bar identity and event status (text plus tone, never color alone).
    assert.ok(html.includes('Team Lambda'), 'team name renders in the top bar')
    assert.ok(html.includes('Asha Verma'), 'participant name renders under the team name')
    assert.ok(html.includes('Live'), 'active round renders the Live status chip')
    assert.ok(hasText(html, 'Level 2'), 'server pointer renders the level chip')
    // Countdown: no server-clock offset exists in SSR, so the shell must
    // show the explicit waiting state, never a client-derived time.
    assert.ok(html.includes('Syncing clock'), 'countdown renders the explicit server-sync state')
    assert.ok(!html.includes('role="timer"'), 'no timer role without a server-anchored value')
    // Account affordance and sign out stay in the top bar.
    assert.ok(html.includes('AV'), 'avatar shows the participant initials')
    assert.ok(html.includes('aria-label="Open account page"'), 'avatar is a named account control')
    assert.ok(html.includes('Sign out'), 'sign out stays reachable')
    // Skip link survives the rebuild.
    assert.ok(html.includes('Skip to content'), 'skip link remains the first control')
    assert.ok(html.includes('CONTENT'), 'children render inside the shell content region')
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await stop()
  }
})

test('shell sidebar keeps the five standing routes plus the server-derived current level entry', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    mockFetch(SHELL_ROUTES)
    const html = await renderShell(load)
    for (const label of ['Dashboard', 'Submissions', 'Results', 'Leaderboard', 'Account']) {
      assert.ok(html.includes(`>${label}</span>`), `${label} renders as a sidebar item`)
    }
    assert.ok(html.includes('aria-label="Participant console"'), 'the sidebar nav keeps its landmark label')
    assert.ok(html.includes('Current level'), 'the current level entry renders')
    assert.ok(html.includes('/level/2/run'), 'current level entry points at the server resume target (pointer exec)')
    assert.ok(html.includes('aria-label="Collapse sidebar"'), 'the sidebar exposes a collapse control')
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await stop()
  }
})

test('shell progression list renders server levels with gate and done affordances', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    mockFetch(SHELL_ROUTES)
    const html = await renderShell(load)
    assert.ok(html.includes('Progression'), 'the progression section renders')
    assert.ok(html.includes('Recon'), 'level names render from /v1/levels')
    assert.ok(html.includes('Patch'), 'current level name renders')
    assert.ok(html.includes('is-current'), 'the pointer level is marked current')
    assert.ok(html.includes('is-completed'), 'a done level is marked completed')
    assert.ok(html.includes('is-locked'), 'a gated-off level is marked locked')
    assert.ok(/<button[^>]*disabled[^>]*title="Finish the previous level to continue"/.test(html), 'the locked level button is inert with its gate reason as the tooltip')
    assert.ok(html.includes('aria-label="Open workspace"') === false, 'no fabricated actions in the sidebar')
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await stop()
  }
})

test('shell renders paused and schedule-pending states without inventing a countdown', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    const pausedState = {
      ...STATE_ACTIVE,
      round: { ...STATE_ACTIVE.round, status: 'active', paused: true },
    }
    mockFetch(SHELL_ROUTES.map((r) => (r.match === '/v1/state' ? { ...r, body: pausedState } : r)))
    const pausedHtml = await renderShell(load)
    assert.ok(pausedHtml.includes('Paused'), 'a paused round renders the explicit Paused chip and countdown')

    const noRoundState = { ...STATE_ACTIVE, round: null }
    mockFetch(
      SHELL_ROUTES.map((r) => {
        if (r.match === '/v1/state') return { ...r, body: noRoundState }
        if (r.match === '/v1/progress') return { ...r, body: { ...PROGRESS, pointer: null } }
        if (r.match === '/v1/levels') return { ...r, body: { ...LEVELS, pointer: null } }
        return r
      }),
    )
    const noRoundHtml = await renderShell(load)
    assert.ok(noRoundHtml.includes('Schedule pending'), 'a missing round renders the explicit schedule state')
    assert.ok(noRoundHtml.includes('Current level'), 'the current level entry still renders')
    assert.ok(!noRoundHtml.includes('/level/2/run'), 'without a pointer no level route is linked from the entry')
    assert.ok(noRoundHtml.includes('Live') === false, 'no Live chip without an active round')
  } finally {
    unmockFetch()
    clearExposedAuthContext()
    await stop()
  }
})
