// Render tests for the real LevelWorkspace page (/level/:n/run) - the TODO
// section 4 / AUD-042 item naming the participant workspace component as
// render-untested. The states pinned here are the page's own query-driven
// branches for the level-3 editable workspace:
//   - LOADED: server workspace data renders the header chips, the repository
//     file tree in the explorer sidebar, the editor area (no file open), the
//     submission dock and the bottom panel tab row (VS Code-shaped IDE
//     composition on doctrine tokens);
//   - LOADING: the workspace query has no data yet, so the "Opening
//     workspace" shell renders and no repository content leaks;
//   - GATE ERROR: the workspace fetch answers the LEVEL_NOT_OPEN envelope
//     the backend gate emits; the page surfaces the server message with its
//     "Check again" retry control instead of the generic error banner;
//   - NETWORK ERROR: the workspace fetch is rejected outright; the page
//     renders the connection banner with the NETWORK code and Retry button.
//
// The page is rendered through its real wiring: useQuery keys prefetched
// through the app's api() module with the mocked fetch, the real AuthProvider
// (its restoring state is the workspace's SSR boot state), and the router at
// /level/3/run so useParams supplies the level number.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// page's real queryFns (exact queryKey literals and request-URL fragments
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
import { startHarness, mockFetch, unmockFetch, plainText, assertQueryContract, assert } from './harness.mjs'

const PAGE_SRC = fileURLToPath(new URL('../../src/pages/participant/LevelWorkspace.tsx', import.meta.url))
const SESSION_HOOKS_SRC = fileURLToPath(new URL('../../src/lib/event-session.ts', import.meta.url))
const API_LEVELS_SRC = fileURLToPath(new URL('../../src/lib/api-levels.ts', import.meta.url))


function levelSummary(levelNo, participantStatus, stageStatus = 'active') {
  return {
    level_no: levelNo,
    name: `Level ${levelNo}`,
    stage_id: `st-${levelNo}`,
    status: stageStatus,
    starts_at: null,
    ends_at: null,
    ends_at_effective: null,
    grace_seconds: 3,
    max_points: 100,
    gate_allowed: levelNo <= 3,
    gate_reason: '',
    participant_status: participantStatus,
  }
}

function levelsPayload() {
  return {
    levels: [
      levelSummary(1, 'submitted', 'ended'),
      levelSummary(2, 'submitted', 'ended'),
      levelSummary(3, 'in_progress'),
      levelSummary(4, 'locked', 'draft'),
    ],
    pointer: { level_no: 3, node: 'exec' },
  }
}

function progressPayload() {
  const gate = (allowed) => ({ allowed, reason: '', waiting_on: [], stage_status: 'active' })
  return {
    pointer: { level_no: 3, node: 'exec' },
    levels: [
      { level_no: 1, status: 'submitted', gate: gate(true) },
      { level_no: 2, status: 'submitted', gate: gate(true) },
      { level_no: 3, status: 'in_progress', gate: gate(true) },
      { level_no: 4, status: 'locked', gate: gate(false) },
    ],
    teammates: [{ name: 'Asha', levels: { 1: 'submitted', 2: 'submitted', 3: 'in_progress', 4: 'locked' } }],
    repo_option: { option_key: 'A', title: 'Marina' },
  }
}

function workspacePayload() {
  return {
    level_no: 3,
    stage_id: 'st-3',
    editable: true,
    repo_option: { option_key: 'A', title: 'Option A: Marina' },
    challenge_id: '11111111-1111-4111-8111-111111111111',
    workspace_brief_md: '# Level 3 repair brief',
    files: [
      { path: 'config/default.js', lang: 'javascript', size_bytes: 900, line_count: 40 },
      { path: 'domain/search.js', lang: 'javascript', size_bytes: 1400, line_count: 60 },
      { path: 'http/routes/notes.js', lang: 'javascript', size_bytes: 2100, line_count: 80 },
    ],
    draft: { payload: {}, version: 0, updated_at: null },
    ends_at_effective: null,
    grace_seconds: 3,
    limits: { max_span: 25, max_flags: 12, max_locations: 1 },
  }
}

/** The participant-session GET routes the page reads (levels + progress). */
function sessionRoutes() {
  return [
    { match: '/v1/levels', body: levelsPayload() },
    { match: '/v1/progress', body: progressPayload() },
  ]
}

async function renderWorkspace(harness, { queries, fetch } = {}) {
  const { AuthProvider } = await harness.load('/src/lib/auth.tsx')
  const LevelWorkspace = (await harness.load('/src/pages/participant/LevelWorkspace.tsx')).default
  const { api } = await harness.load('/src/lib/api.ts')
  const qc = new QueryClient({
    // retryOnMount: false keeps observers from flipping cached errors back to
    // pending during the render (same trick as the admin_levels suite).
    defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
  })
  for (const q of queries ?? [
    { key: ['levels'], path: '/v1/levels' },
    { key: ['progress'], path: '/v1/progress' },
  ]) {
    if (q.reject) {
      await qc.fetchQuery({ queryKey: q.key, queryFn: () => api(q.path) }).catch(() => undefined)
    } else {
      await qc.prefetchQuery({ queryKey: q.key, queryFn: () => api(q.path) })
    }
  }
  const html = renderToString(
    createElement(
      QueryClientProvider,
      { client: qc },
      createElement(
        MemoryRouter,
        { initialEntries: ['/level/3/run'] },
        createElement(
          AuthProvider,
          null,
          createElement(
            Routes,
            null,
            createElement(Route, { path: '/level/:levelNo/run', element: createElement(LevelWorkspace) }),
          ),
        ),
      ),
    ),
  )
  return { html, qc }
}

test('LevelWorkspace renders the loaded editable workspace from server data', async () => {
  const harness = await startHarness()
  try {
    const calls = mockFetch([
      ...sessionRoutes(),
      { match: '/v1/levels/3/workspace', body: workspacePayload() },
    ])
    const { html } = await renderWorkspace(harness, {
      queries: [
        { key: ['levels'], path: '/v1/levels' },
        { key: ['progress'], path: '/v1/progress' },
        { key: ['level-workspace', 3], path: '/v1/levels/3/workspace' },
      ],
    })
    const text = plainText(html)
    // Header: the exhibit, the workspace title, the repo option, editable.
    assert.ok(text.includes('WS-3'), 'the workspace exhibit number renders')
    assert.ok(text.includes('Level 3 workspace'), 'the workspace title renders')
    assert.ok(text.includes('Option A'), 'the locked repository option renders in the header')
    assert.ok(html.includes('editable'), 'the editable chip renders for level 3')
    // Node exposes a navigator stub without onLine, so the SSR chip honestly
    // reports the environment's connection state; both documented values are
    // valid renders (the browser-only flip is covered by lib-level tests).
    assert.ok(
      html.includes('>online<') || html.includes('>offline<'),
      'the connection chip renders its online/offline state',
    )
    // Repository panel: the file tree from the server payload.
    assert.ok(html.includes('Repository files'), 'the repository files panel renders')
    assert.ok(html.includes('config/default.js'), 'the first server file renders in the tree')
    assert.ok(html.includes('domain/search.js'), 'the second server file renders in the tree')
    assert.ok(html.includes('http/routes/notes.js'), 'the third server file renders in the tree')
    // Editor area with no file open yet (activePath starts null).
    assert.ok(html.includes('No file open'), 'the editor area states no file is open')
    // Bottom panel tab row for the editable level (the panel body stays
    // collapsed until opened, so its tab label is the pinned surface).
    assert.ok(html.includes('Build and run'), 'the build and run bottom panel tab renders')
    assert.ok(html.includes('>Submission<'), 'the submission dock tab renders')
    assert.ok(html.includes('Submit level'), 'the submit control renders')
    assert.ok(html.includes('Upload artifact'), 'the artifact upload control renders')
    assert.ok(
      html.includes('No artifact staged yet. Submitting uses the computed draft diff.'),
      'the computed-diff submit path is stated',
    )
    assert.ok(!html.includes('Opening workspace'), 'the loading shell must be gone once data arrived')
    assert.ok(!html.includes('Could not open the workspace'), 'no error surface on the loaded path')
    // Real wiring: exactly the three session GETs the page reads prefetched.
    assert.equal(calls.length, 3)
    assert.deepEqual(
      calls.map((c) => c.path).sort(),
      ['/v1/levels', '/v1/levels/3/workspace', '/v1/progress'].sort(),
    )
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('LevelWorkspace renders the opening shell while the workspace query is pending', async () => {
  const harness = await startHarness()
  try {
    // Only the session queries are prefetched: the workspace itself has no
    // data yet, so the page must render its loading shell (not an error).
    const calls = mockFetch(sessionRoutes())
    const { html } = await renderWorkspace(harness)
    assert.ok(html.includes('Opening workspace'), 'the opening-workspace loading shell renders')
    assert.ok(!html.includes('Repository files'), 'no repository content may render while loading')
    assert.ok(!html.includes('Could not open the workspace'), 'pending is not an error')
    assert.ok(plainText(html).includes('Level 3 workspace'), 'the header still renders from the session queries')
    assert.equal(calls.length, 2, 'only the session GETs fired')
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('LevelWorkspace surfaces the LEVEL_NOT_OPEN gate envelope with its retry control', async () => {
  const harness = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const { AuthProvider } = await harness.load('/src/lib/auth.tsx')
    const LevelWorkspace = (await harness.load('/src/pages/participant/LevelWorkspace.tsx')).default
    const { api } = await harness.load('/src/lib/api.ts')
    globalThis.fetch = async (path) => {
      if (path === '/v1/levels/3/workspace') {
        return {
          ok: false,
          status: 409,
          headers: new Map(),
          json: async () => ({
            error: {
              code: 'LEVEL_NOT_OPEN',
              message: 'This level has not opened yet.',
              request_id: 'req-gate-001',
              details: {},
            },
          }),
        }
      }
      return {
        ok: true,
        status: 200,
        headers: new Map(),
        json: async () => (path === '/v1/levels' ? levelsPayload() : progressPayload()),
      }
    }
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
    })
    await qc.prefetchQuery({ queryKey: ['levels'], queryFn: () => api('/v1/levels') })
    await qc.prefetchQuery({ queryKey: ['progress'], queryFn: () => api('/v1/progress') })
    await qc.fetchQuery({ queryKey: ['level-workspace', 3], queryFn: () => api('/v1/levels/3/workspace') }).catch(
      () => undefined,
    )
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/level/3/run'] },
          createElement(
            AuthProvider,
            null,
            createElement(
              Routes,
              null,
              createElement(Route, { path: '/level/:levelNo/run', element: createElement(LevelWorkspace) }),
            ),
          ),
        ),
      ),
    )
    // The gate-blocked banner: the server's own message plus the bounded
    // "Check again" retry - not the generic workspace error banner.
    assert.ok(html.includes('This level has not opened yet.'), 'the server gate message surfaces verbatim')
    assert.ok(html.includes('The server re-checks the gate on every entry'), 'the gate honesty line renders')
    assert.ok(html.includes('Check again'), 'the gate retry control renders')
    assert.ok(html.includes('Dashboard'), 'the dashboard escape control renders')
    assert.ok(!html.includes('Could not open the workspace'), 'the gate path must not use the generic error banner')
    assert.ok(!html.includes('Repository files'), 'no repository content renders while the gate blocks')
    assert.ok(!html.includes('Opening workspace'), 'the loading shell is not used for an error')
  } finally {
    globalThis.fetch = savedFetch
    await harness.stop()
  }
})

test('LevelWorkspace surfaces a rejected workspace fetch as the connection banner with Retry', async () => {
  const harness = await startHarness()
  try {
    // The workspace route is absent from the mock: the harness rejects the
    // fetch outright (network failure), which api() normalizes to a NETWORK
    // ApiRequestError. The page must render the honest connection banner.
    const calls = mockFetch(sessionRoutes())
    const { html } = await renderWorkspace(harness, {
      queries: [
        { key: ['levels'], path: '/v1/levels' },
        { key: ['progress'], path: '/v1/progress' },
        { key: ['level-workspace', 3], path: '/v1/levels/3/workspace', reject: true },
      ],
    })
    assert.ok(html.includes('Connection problem'), 'the network banner title renders')
    assert.ok(
      html.includes('Cannot reach the platform API. Check your connection and retry.'),
      'the network failure message renders',
    )
    assert.ok(plainText(html).includes('code: NETWORK'), 'the banner states the NETWORK code')
    assert.ok(html.includes('>Retry</button>'), 'the retry control renders')
    assert.ok(!html.includes('Repository files'), 'no repository content renders on a failed load')
    assert.ok(!html.includes('Check again'), 'the gate path is not used for network failures')
    // The rejected workspace request is still recorded on the wire log (the
    // harness logs the attempt before matching routes), so exactly three
    // fetches left: two session GETs plus the rejected workspace GET.
    assert.equal(calls.length, 3, 'the two session GETs plus the rejected workspace GET fired')
    assert.equal(calls[2].path, '/v1/levels/3/workspace', 'the rejected request is the workspace load')
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test("query contract: the prefetched keys and URLs appear in the pages' real queryFns (PDF-MAJ-4)", async () => {
  // The SSR prefetch is test-owned; the fixtures above are aligned to the
  // component, and this pin reads the real source so future key/URL drift
  // fails here instead of rendering green from the prefetched cache.
  const pageSrc = await readFile(PAGE_SRC, 'utf8')
  assertQueryContract(
    pageSrc,
    [{ key: "['level-workspace', n]" }],
    'src/pages/participant/LevelWorkspace.tsx',
  )
  const sessionSrc = await readFile(SESSION_HOOKS_SRC, 'utf8')
  assertQueryContract(
    sessionSrc,
    [
      { key: "['levels']" },
      { key: "['progress']" },
    ],
    'src/lib/event-session.ts',
  )
  const apiLevelsSrc = await readFile(API_LEVELS_SRC, 'utf8')
  assertQueryContract(
    apiLevelsSrc,
    [
      { key: "'/v1/levels'" },
      { key: "'/v1/progress'" },
      { key: '/v1/levels/${level}/workspace' },
    ],
    'src/lib/api-levels.ts',
  )
})
