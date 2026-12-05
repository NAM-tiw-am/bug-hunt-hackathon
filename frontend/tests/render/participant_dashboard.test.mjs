// Render tests for the restyled participant Dashboard (looksWant round):
// the arena composition (page header, numbered level rows, stat grid,
// podium, quick-action records) rendered over the SAME server queries.
//
// Every fixture mirrors a real /v1 payload shape; assertions check the
// composition AND that the values shown are the server's values (score,
// rank, statuses), not a local derivation.

import { test } from 'node:test'
import { createElement } from 'react'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, hasText, plainText, assert } from './harness.mjs'

const LEVELS = {
  levels: [
    {
      level_no: 1,
      name: 'Recon',
      stage_id: 'stage-1',
      status: 'ended',
      starts_at: '2026-12-06T08:00:00Z',
      ends_at: '2026-12-06T08:40:00Z',
      ends_at_effective: '2026-12-06T08:40:00Z',
      grace_seconds: 60,
      max_points: 125,
      gate_allowed: true,
      gate_reason: '',
      participant_status: 'submitted',
    },
    {
      level_no: 2,
      name: 'Patch',
      stage_id: 'stage-2',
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
      stage_id: 'stage-3',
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
  team_id: 'team-1',
  team_name: 'Team Lambda',
  event_id: 'event-1',
  is_lead: false,
  repo_option: null,
  members: [],
}

const POINTS = {
  team_id: 'team-1',
  levels: [
    {
      level_no: 1,
      name: 'Recon',
      components: {},
      total: 100,
      points: 83.5,
      score: 100,
      max_points: 125,
      evaluation_status: 'complete',
    },
  ],
  total: 83.5,
  points: 83.5,
  released: true,
  released_total: 83.5,
}

const STATE = {
  server_time: '2026-12-06T09:00:00Z',
  round: {
    id: 'stage-2',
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

const LEADERBOARD = {
  visible: true,
  version: 0,
  snapshot: {
    stage_id: 'stage-1',
    event_id: 'event-1',
    generated_at: '2026-12-06T09:00:00Z',
    rows: [
      { rank: 1, team_id: 'team-9', team_name: 'Team Delta', score: 120, invalid_reports: 0, last_accepted_at: null },
      { rank: 2, team_id: 'team-1', team_name: 'Team Lambda', score: 83.5, invalid_reports: 0, last_accepted_at: null },
      { rank: 3, team_id: 'team-3', team_name: 'Team Zeta', score: 60, invalid_reports: 0, last_accepted_at: null },
    ],
  },
}

const ROUTES = [
  { match: '/v1/levels', body: LEVELS },
  { match: '/v1/progress', body: PROGRESS },
  { match: '/v1/team', body: TEAM },
  { match: '/v1/team-points', body: POINTS },
  { match: '/v1/state', body: STATE },
  { match: '/v1/announcements?limit=50', body: { announcements: [] } },
  { match: '/v1/leaderboard/stage-1', body: LEADERBOARD },
]

const QUERIES = [
  { key: ['levels'], path: '/v1/levels' },
  { key: ['progress'], path: '/v1/progress' },
  { key: ['team'], path: '/v1/team' },
  { key: ['team-points'], path: '/v1/team-points' },
  { key: ['state'], path: '/v1/state' },
  { key: ['announcements'], path: '/v1/announcements?limit=50' },
  { key: ['leaderboard', 'stage-1', 0], path: '/v1/leaderboard/stage-1' },
]

async function renderDashboard(load) {
  const { AuthProvider } = await load('/src/lib/auth.tsx')
  const Dashboard = (await load('/src/pages/participant/Dashboard.tsx')).default
  return renderWithQueries({
    load,
    element: createElement(AuthProvider, null, createElement(Dashboard)),
    queries: QUERIES,
    routerPath: '/dashboard',
  })
}

test('Dashboard renders the arena page header with the server team identity', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch(ROUTES)
    const { html } = await renderDashboard(load)
    assert.ok(html.includes('page-head'), 'the arena page head renders')
    assert.ok(html.includes('Participant console / Fall Back'), 'the eyebrow overline renders')
    assert.ok(html.includes('>Dashboard</h1>'), 'the display title renders')
    assert.ok(html.includes('Team Lambda'), 'the team chip renders from /v1/team')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Dashboard level rows render server statuses, the NOW marker, and point metadata', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch(ROUTES)
    const { html } = await renderDashboard(load)
    const text = plainText(html)
    assert.ok(html.includes('level-row'), 'arena level rows render')
    assert.ok(html.includes('is-current'), 'the pointer level carries the current state')
    assert.ok(html.includes('is-completed'), 'the done level carries the completed state')
    assert.ok(html.includes('level-row__now'), 'the NOW marker renders on the current level')
    assert.ok(text.includes('NOW'), 'the NOW marker is readable text, not color alone')
    assert.ok(hasText(html, 'Max 125 points'), 'the completed level shows its real max points')
    assert.ok(html.includes('Harden'), 'locked level names render from /v1/levels')
    assert.ok(html.includes('Finish the previous level to continue'), 'the gate reason renders verbatim')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Dashboard points card renders the stat grid and the per-level score meter', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch(ROUTES)
    const { html } = await renderDashboard(load)
    assert.ok(html.includes('stat-grid'), 'the stat grid renders')
    assert.ok(html.includes('Total points'), 'the total label renders')
    assert.ok(hasText(html, '83.5'), 'the server score renders as the stat value')
    assert.ok(html.includes('Waiting on evaluation release') === false, 'the released sub-line matches the released flag')
    assert.ok(html.includes('aria-label="Level 1 score against its maximum"'), 'the meter keeps its accessible label')
    assert.ok(html.includes('aria-valuenow="100"'), 'the meter value is the server score')
    assert.ok(html.includes('width:80%'), 'the fill matches 100 of 125 points')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Dashboard leaderboard renders the podium and the dense standings table from the snapshot', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch(ROUTES)
    const { html } = await renderDashboard(load)
    assert.ok(html.includes('podium'), 'the podium renders')
    assert.ok(hasText(html, 'RANK 1'), 'place cards carry readable rank text')
    assert.ok(html.includes('Team Delta'), 'the leading team renders from the snapshot')
    assert.ok(html.includes('is-place-1'), 'first place is marked')
    assert.ok(html.includes('is-own'), 'the signed-in team card is marked own')
    assert.ok(html.includes('Your team'), 'the own marker is text, not color alone')
    assert.ok(hasText(html, '120'), 'the leading score renders')
    assert.ok(html.includes('highlight-row'), 'the full table highlights the own team row')
    assert.ok(html.includes('Snapshot generated'), 'the snapshot timestamp renders')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Dashboard records card renders the quick-action rows to the standing routes', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch(ROUTES)
    const { html } = await renderDashboard(load)
    assert.ok(html.includes('quick-actions'), 'the quick action list renders')
    for (const [href, label] of [
      ['/app/submissions', 'Flag submissions'],
      ['/app/results', 'Results'],
      ['/app/leaderboard', 'Leaderboard'],
      ['/app/account', 'Account'],
    ]) {
      assert.ok(html.includes(`href="${href}"`), `${label} links to ${href}`)
    }
    assert.ok(html.includes('Event details'), 'the public event link survives')
  } finally {
    unmockFetch()
    await stop()
  }
})
