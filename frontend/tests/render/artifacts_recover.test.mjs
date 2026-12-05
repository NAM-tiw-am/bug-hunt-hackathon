// Render tests for the REM-045 artifact lifecycle wiring and the F-B-02
// missed-level recovery wiring (the participant-panel endpoints that existed
// on the backend with zero frontend callers):
//   - ArtifactsPanel OPEN: the list query fires GET /v1/uploads and renders
//     the rows with lifecycle chips, the team quota line, per-row Refresh
//     status and the staged-only Delete control;
//   - ArtifactsPanel CLOSED: zero artifact requests fire, which is what keeps
//     the workspace's pinned load contract (exactly the three session GETs
//     asserted by level_workspace.test.mjs) unchanged;
//   - Dashboard: a level whose participant_status is 'missed' renders the
//     Recover action that calls POST /v1/levels/{n}/recover, but only while
//     the client-side ROUND_ENDED mirror says the window is plausibly open
//     (stage not past its window); a missed level whose stage has ended
//     renders a muted "window closed" chip instead of a button the server
//     would reject with ROUND_ENDED.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// real queryKey literals and call sites in the sources so key/URL drift fails
// here instead of rendering green from the prefetched cache (PDF-MAJ-4).

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, plainText, assertQueryContract, assert } from './harness.mjs'

const PANEL_SRC = fileURLToPath(new URL('../../src/components/workspace/ArtifactsPanel.tsx', import.meta.url))
const WORKSPACE_SRC = fileURLToPath(new URL('../../src/pages/participant/LevelWorkspace.tsx', import.meta.url))
const DASHBOARD_SRC = fileURLToPath(new URL('../../src/pages/participant/Dashboard.tsx', import.meta.url))
const API_LEVELS_SRC = fileURLToPath(new URL('../../src/lib/api-levels.ts', import.meta.url))

function artifactsPayload() {
  return {
    artifacts: [
      {
        artifact_id: '11111111-1111-4111-8111-111111111111',
        level_no: 3,
        kind: 'zip',
        filename: 'level3-fix.zip',
        size_bytes: 1200,
        status: 'staged',
        created_at: '2026-12-04T10:00:00',
      },
      {
        artifact_id: '22222222-2222-4222-8222-222222222222',
        level_no: 2,
        kind: 'diff',
        filename: 'level2-changes.diff',
        size_bytes: 800,
        status: 'submitted',
        created_at: '2026-12-03T09:00:00',
      },
    ],
    used_bytes: 2000,
    quota_bytes: 67108864,
  }
}

function levelSummary(levelNo, participantStatus, stageStatus, endsAtEffective = null) {
  return {
    level_no: levelNo,
    name: `Level ${levelNo}`,
    stage_id: `st-${levelNo}`,
    status: stageStatus,
    starts_at: null,
    ends_at: null,
    ends_at_effective: endsAtEffective,
    grace_seconds: 3,
    max_points: 100,
    gate_allowed: levelNo <= 2,
    gate_reason: '',
    participant_status: participantStatus,
  }
}

function missedLevelsPayload() {
  return {
    levels: [
      // Missed while its stage window is still open: the Recover action is
      // offered (the SSR clock is unknown, so the client-side gate defers to
      // server truth for the window check; the stage status passes it).
      levelSummary(1, 'missed', 'active', '2099-01-01T00:00:00'),
      levelSummary(2, 'available', 'active'),
      levelSummary(3, 'locked', 'draft'),
      // Missed after the stage ended: the server gate would answer
      // ROUND_ENDED, so the dashboard renders a muted "window closed" chip
      // instead of an always-failing Recover button.
      levelSummary(4, 'missed', 'ended'),
    ],
    pointer: { level_no: 2, node: 'explain' },
  }
}

function missedProgressPayload() {
  const gate = (allowed) => ({ allowed, reason: '', waiting_on: [], stage_status: 'active' })
  return {
    pointer: { level_no: 2, node: 'explain' },
    levels: [
      { level_no: 1, status: 'missed', gate: gate(true) },
      { level_no: 2, status: 'available', gate: gate(true) },
      { level_no: 3, status: 'locked', gate: gate(false) },
      { level_no: 4, status: 'missed', gate: gate(false) },
    ],
    teammates: [{ name: 'Asha', levels: { 1: 'missed', 2: 'available', 3: 'locked', 4: 'missed' } }],
    repo_option: null,
  }
}

test('ArtifactsPanel renders the artifact list, lifecycle chips and quota line from GET /v1/uploads', async () => {
  const harness = await startHarness()
  try {
    const calls = mockFetch([{ match: '/v1/uploads', body: artifactsPayload() }])
    const { ArtifactsPanel } = await harness.load('/src/components/workspace/ArtifactsPanel.tsx')
    const { api } = await harness.load('/src/lib/api.ts')
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
    })
    await qc.prefetchQuery({ queryKey: ['artifacts', 0], queryFn: () => api('/v1/uploads') })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(ArtifactsPanel, {
          open: true,
          levelNo: 3,
          refreshTick: 0,
          submitTargetId: null,
          onUseForSubmission: () => {},
          onDeleted: () => {},
        }),
      ),
    )
    const text = plainText(html)
    // The panel title and the server quota line.
    assert.ok(text.includes('My artifacts'), 'the panel title renders')
    assert.ok(text.includes('Team storage:'), 'the team quota line renders')
    assert.ok(text.includes('64.00 MiB'), 'the quota ceiling from the server payload renders')
    // Rows with lifecycle chips for every status in the payload.
    assert.ok(text.includes('level3-fix.zip'), 'the staged artifact filename renders')
    assert.ok(text.includes('level2-changes.diff'), 'the submitted artifact filename renders')
    assert.ok(text.includes('staged'), 'the staged lifecycle chip renders')
    assert.ok(text.includes('submitted'), 'the submitted lifecycle chip renders')
    // Row actions: Refresh status on every row; Use for submission and Delete
    // on the staged row of the current level only.
    assert.ok(text.includes('Refresh status'), 'the per-row refresh control renders')
    assert.ok(text.includes('Use for submission'), 'the staged row offers itself as the submit target')
    assert.ok(text.includes('Delete'), 'the staged row offers the delete control')
    assert.ok(!text.includes('No artifacts yet'), 'the empty state must not render with rows present')
    // Real wiring: exactly one artifact GET left the mocked fetch.
    assert.equal(calls.length, 1, 'only the artifacts list GET fired')
    assert.equal(calls[0].path, '/v1/uploads')
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('ArtifactsPanel closed fires zero artifact requests (the workspace 3-GET contract is untouched)', async () => {
  const harness = await startHarness()
  try {
    // No routes are registered at all: any fetch the panel fires while closed
    // would throw, so this pins the enabled: open on-demand contract.
    const calls = mockFetch([])
    const { ArtifactsPanel } = await harness.load('/src/components/workspace/ArtifactsPanel.tsx')
    const html = renderToString(
      createElement(QueryClientProvider, { client: new QueryClient() }, createElement(ArtifactsPanel, {
        open: false,
        levelNo: 3,
        refreshTick: 0,
        submitTargetId: null,
        onUseForSubmission: () => {},
        onDeleted: () => {},
      })),
    )
    assert.equal(calls.length, 0, 'zero artifact requests fire while the panel is closed')
    assert.ok(!html.includes('My artifacts'), 'the closed panel renders nothing')
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test('Dashboard renders the Recover action on a missed level row', async () => {
  const harness = await startHarness()
  try {
    const calls = mockFetch([
      { match: '/v1/levels', body: missedLevelsPayload() },
      { match: '/v1/progress', body: missedProgressPayload() },
    ])
    const { AuthProvider } = await harness.load('/src/lib/auth.tsx')
    const Dashboard = (await harness.load('/src/pages/participant/Dashboard.tsx')).default
    const { api } = await harness.load('/src/lib/api.ts')
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
    })
    await qc.prefetchQuery({ queryKey: ['levels'], queryFn: () => api('/v1/levels') })
    await qc.prefetchQuery({ queryKey: ['progress'], queryFn: () => api('/v1/progress') })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/dashboard'] },
          createElement(AuthProvider, null, createElement(Dashboard)),
        ),
      ),
    )
    const text = plainText(html)
    assert.ok(text.includes('Level status'), 'the level status card renders')
    assert.ok(text.includes('missed'), 'the missed participant status renders on the level rows')
    // Level 1 (missed, stage still active) offers the Recover action exactly
    // once; level 4 (missed after its stage ended) renders the muted chip the
    // client-side ROUND_ENDED mirror substitutes for an always-failing button.
    assert.equal(
      (html.match(/Recover<\/button>/g) ?? []).length,
      1,
      'only the recoverable missed level renders the Recover action',
    )
    assert.ok(text.includes('window closed'), 'the window-closed missed level renders the muted chip instead')
    // The level the participant controls follow (level 2) keeps its normal
    // primary action and no recover control, exactly as the server state says.
    assert.ok(!html.includes('Recover...'), 'no phantom recovering state renders')
    // Real wiring: the two session GETs the page reads prefetched.
    assert.equal(calls.length, 2, 'only the levels and progress GETs fired')
    assert.deepEqual(calls.map((c) => c.path).sort(), ['/v1/levels', '/v1/progress'].sort())
  } finally {
    unmockFetch()
    await harness.stop()
  }
})

test("query contract: the artifact lifecycle and recover wiring appears in the pages' real sources (PDF-MAJ-4)", async () => {
  // The SSR prefetch above is test-owned; this pin reads the real sources so
  // future key/URL drift fails here instead of rendering green from the
  // prefetched cache.
  const panelSrc = await readFile(PANEL_SRC, 'utf8')
  assertQueryContract(
    panelSrc,
    [{ key: "['artifacts', refreshTick]" }],
    'src/components/workspace/ArtifactsPanel.tsx',
  )
  const workspaceSrc = await readFile(WORKSPACE_SRC, 'utf8')
  assertQueryContract(
    workspaceSrc,
    [{ key: 'ArtifactsPanel' }],
    'src/pages/participant/LevelWorkspace.tsx',
  )
  const dashboardSrc = await readFile(DASHBOARD_SRC, 'utf8')
  assertQueryContract(
    dashboardSrc,
    [{ key: 'recoverLevel(' }],
    'src/pages/participant/Dashboard.tsx',
  )
  const apiLevelsSrc = await readFile(API_LEVELS_SRC, 'utf8')
  assertQueryContract(
    apiLevelsSrc,
    [
      { key: 'fetchArtifacts' },
      { key: 'fetchArtifactStatus' },
      { key: 'deleteArtifact' },
      { key: 'recoverLevel' },
      { key: '`/v1/levels/${levelNo}/recover`' },
    ],
    'src/lib/api-levels.ts',
  )
})
