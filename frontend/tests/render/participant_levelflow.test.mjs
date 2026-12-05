// Render tests for the restyled level flow pages (looksWant round): Level
// Explain, Level Rules, and the Level KnowMore repository option viewer.
// The arena page head, chip row, and panel composition assert over the real
// server queries; fixtures mirror /v1 payload shapes and carry no demo data.
//
// The pages read :levelNo (and :optionKey) from the URL, so each test mounts
// its own param route instead of the harness's flat routerPath wrapper.

import { test } from 'node:test'
import { createElement } from 'react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, hasText, plainText, assert } from './harness.mjs'

const LEVELS = {
  levels: [
    {
      level_no: 1,
      name: 'Recon',
      stage_id: 'stage-1',
      status: 'active',
      starts_at: '2026-12-06T08:00:00Z',
      ends_at: '2026-12-06T08:40:00Z',
      ends_at_effective: '2026-12-06T08:40:00Z',
      grace_seconds: 60,
      max_points: 100,
      gate_allowed: true,
      gate_reason: '',
      participant_status: 'available',
    },
  ],
  pointer: { level_no: 1, node: 'explain' },
}

const PROGRESS = {
  pointer: { level_no: 1, node: 'explain' },
  levels: [],
  teammates: [],
  repo_option: { option_key: 'a', title: 'Marina ledger' },
}

const TEAM = {
  team_id: 'team-1',
  team_name: 'Team Lambda',
  event_id: 'event-1',
  is_lead: true,
  repo_option: {
    option_key: 'a',
    challenge_version_id: 'cv-1',
    locked_at: '2026-12-06T08:10:00Z',
    lock_source: 'lead',
    idempotency_key: 'idem-1',
    locked_by_name: 'Asha Verma',
    title: 'Marina ledger',
    slug: 'marina-ledger',
  },
  members: [],
}

const CONTENT = {
  level_no: 1,
  stage_id: 'stage-1',
  stage_status: 'active',
  gate: { open: true, reason: '' },
  explain_markdown: '# Recon brief\n\nRead the repository and report the planted defects.',
  instructions_markdown: '# Marina ledger README\n\nFiles and structure notes.',
  title: 'Recon: the intake brief',
  starts_at: '2026-12-06T08:00:00Z',
  ends_at_effective: '2026-12-06T08:40:00Z',
  grace_seconds: 60,
  repo_option: { option_key: 'a', title: 'Marina ledger' },
  pointer: { level_no: 1, node: 'explain' },
  is_lead: true,
  repo_options: [
    { option_key: 'a', label: 'Marina ledger', description: 'Harbor booking service with ledger defects.' },
    { option_key: 'b', label: 'Quay scheduler', description: 'Berth scheduling service with concurrency defects.' },
  ],
}

const COMMON_QUERIES = [
  { key: ['levels'], path: '/v1/levels' },
  { key: ['progress'], path: '/v1/progress' },
  { key: ['team'], path: '/v1/team' },
  { key: ['level-content', 1], path: '/v1/levels/1/content' },
]

const COMMON_ROUTES = [
  { match: '/v1/levels', body: LEVELS },
  { match: '/v1/progress', body: PROGRESS },
  { match: '/v1/team', body: TEAM },
  { match: '/v1/levels/1/content', body: CONTENT },
]

function paramElement(page, path, routePath) {
  return createElement(
    MemoryRouter,
    { initialEntries: [path] },
    createElement(Routes, null, createElement(Route, { path: routePath, element: createElement(page) })),
  )
}

test('LevelExplain renders the arena page head with the window chips and the brief', async () => {
  const { load, stop } = await startHarness()
  try {
    const LevelExplain = (await load('/src/pages/participant/LevelExplain.tsx')).default
    mockFetch(COMMON_ROUTES)
    const { html } = await renderWithQueries({ load, element: paramElement(LevelExplain, '/level/1/explain', '/level/:levelNo/explain'), queries: COMMON_QUERIES })
    const text = plainText(html)
    assert.ok(html.includes('page-head'), 'the arena page head renders')
    assert.ok(html.includes('Recon: the intake brief'), 'the server title renders')
    assert.ok(hasText(html, 'closes'), 'the window chip renders the effective end prefix')
    assert.ok(hasText(html, 'grace 60s'), 'the grace chip renders from the summary')
    assert.ok(text.includes('Read the repository and report the planted defects.'), 'the brief markdown renders as text')
    assert.ok(html.includes('Repository choice'), 'the level 1 repository lock section renders')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('LevelRules renders the level brief and the published event rules', async () => {
  const { load, stop } = await startHarness()
  try {
    const LevelRules = (await load('/src/pages/participant/LevelRules.tsx')).default
    mockFetch([...COMMON_ROUTES, { match: '/v1/public/rules', body: { rules: { version: 3, body_markdown: '# Event rules\n\nOffline, teams of 4 to 5.', frozen_at: null, event_name: 'Fall Back' } } }])
    const { html } = await renderWithQueries({
      load,
      element: paramElement(LevelRules, '/level/1/rules', '/level/:levelNo/rules'),
      queries: [...COMMON_QUERIES, { key: ['public-rules'], path: '/v1/public/rules' }],
    })
    const text = plainText(html)
    assert.ok(html.includes('page-head'), 'the arena page head renders')
    assert.ok(hasText(html, 'Level 1 rules'), 'the title renders')
    assert.ok(text.includes('Read the repository and report the planted defects.'), 'the level brief renders')
    assert.ok(text.includes('Offline, teams of 4 to 5.'), 'the published rules body renders as text')
    assert.ok(hasText(html, 'version 3'), 'the rules version renders')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('LevelKnowMore renders the option card and locks the brief to the locked option', async () => {
  const { load, stop } = await startHarness()
  try {
    const LevelKnowMore = (await load('/src/pages/participant/LevelKnowMore.tsx')).default
    mockFetch(COMMON_ROUTES)
    const { html } = await renderWithQueries({ load, element: paramElement(LevelKnowMore, '/level/1/repo/a', '/level/:levelNo/repo/:optionKey'), queries: COMMON_QUERIES })
    const text = plainText(html)
    assert.ok(html.includes('page-head'), 'the arena page head renders')
    assert.ok(hasText(html, 'Option A'), 'the option title renders')
    assert.ok(text.includes('Harbor booking service with ledger defects.'), 'the option description renders')
    assert.ok(text.includes('your team'), 'the locked option chip renders (apostrophe is entity-escaped in SSR)')
    assert.ok(text.includes('Files and structure notes.'), 'the locked option brief renders')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('LevelKnowMore keeps the brief locked for the non-locked option', async () => {
  const { load, stop } = await startHarness()
  try {
    const LevelKnowMore = (await load('/src/pages/participant/LevelKnowMore.tsx')).default
    mockFetch(COMMON_ROUTES)
    const { html } = await renderWithQueries({ load, element: paramElement(LevelKnowMore, '/level/1/repo/b', '/level/:levelNo/repo/:optionKey'), queries: COMMON_QUERIES })
    const text = plainText(html)
    assert.ok(hasText(html, 'Option B'), 'the other option renders its own card')
    assert.ok(text.includes('Berth scheduling service with concurrency defects.'), 'the option description renders')
    assert.ok(!text.includes('Files and structure notes.'), 'the locked brief does not leak to the unlocked option')
    assert.ok(text.includes('once the team lead locks the'), 'the unlock notice renders verbatim')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('LevelGuide renders the worked example for the locked repository', async () => {
  const { load, stop } = await startHarness()
  try {
    const LevelGuide = (await load('/src/pages/participant/LevelGuide.tsx')).default
    mockFetch(COMMON_ROUTES)
    const { html } = await renderWithQueries({ load, element: paramElement(LevelGuide, '/level/1/guide', '/level/:levelNo/guide'), queries: COMMON_QUERIES })
    const text = plainText(html)
    assert.ok(html.includes('page-head'), 'the arena page head renders')
    assert.ok(hasText(html, 'Level 1 guide'), 'the title renders')
    assert.ok(html.includes('Marina ledger') && html.includes('Option'), 'the repository option chip renders from the server content')
    assert.ok(text.includes('Files and structure notes.'), 'the worked example markdown renders as text')
    assert.ok(html.includes('Worked example in your repository'), 'the guide panel renders')
  } finally {
    unmockFetch()
    await stop()
  }
})
