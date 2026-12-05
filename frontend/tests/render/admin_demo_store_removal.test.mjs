// Render + source tests for the AUD-003 demo-store removal (TODO §9.1
// "remaining demo-store admin pages"): Overview, Infrastructure (EventConfig
// route), AdminAccounts and NotificationCentre must read only the platform
// API, and the deleted localStorage demo-store family
// (admin/data.ts, admin/store.tsx, admin/types.ts, admin/scoring.ts,
// admin/csv.ts, EventConfig.tsx, ParticipantsTeams.tsx, CsvImportWizard.tsx,
// AdminPasswordReset.tsx) must stay deleted.
//
// The other rewired pages already carry their own removal pins
// (admin_evaluations_ops, admin_malpractice_ops, admin_participants_route,
// admin_reset_removal); this suite closes the remaining pages and adds two
// repo-wide pins:
//   1. the legacy bhctf.admin.workspace.v1 key survives only inside the
//      shell's one-time purge (never read, never rendered),
//   2. every sidebar target in AdminShell.tsx is a route StaffApp.tsx
//      actually mounts, so the organizer sidebar can never link a dead page
//      again (REM-002 Wave 4 split the old App.tsx into ParticipantApp.tsx
//      + StaffApp.tsx; the admin routes live in StaffApp.tsx).
//
// SSR tier: prefetch is test-owned; the query-contract test pins the pages'
// real queryFn literals AND the shared provider's ['admin-events'] literals
// (PDF-MAJ-4). Real fetching flows live in tests/render/client/.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { createElement } from 'react'
import {
  startHarness,
  mockFetch,
  unmockFetch,
  renderWithQueries,
  grepSrc,
  assertQueryContract,
  exposedSelectedEventContext,
  clearExposedSelectedEventContext,
  assert,
} from './harness.mjs'

const SRC_ROOT = fileURLToPath(new URL('../../src', import.meta.url))
// REM-002 Wave 4: the admin route table lives in StaffApp.tsx after the
// participant/staff app split retired the old App.tsx entry.
const APP_SRC = join(SRC_ROOT, 'StaffApp.tsx')
const SHELL_SRC = join(SRC_ROOT, 'admin/AdminShell.tsx')
const SELECTED_EVENT_SRC = join(SRC_ROOT, 'admin/SelectedEvent.tsx')
const OVERVIEW_SRC = join(SRC_ROOT, 'pages/admin/Overview.tsx')
const INFRA_SRC = join(SRC_ROOT, 'pages/admin/Infrastructure.tsx')
const ACCOUNTS_SRC = join(SRC_ROOT, 'pages/admin/AdminAccounts.tsx')
const ANNOUNCEMENTS_HOOK_SRC = join(SRC_ROOT, 'admin/useStaffAnnouncements.ts')

const REMOVED_FILES = [
  'admin/data.ts',
  'admin/store.tsx',
  'admin/types.ts',
  'admin/scoring.ts',
  'admin/csv.ts',
  'admin/CsvImportWizard.tsx',
  'pages/admin/EventConfig.tsx',
  'pages/admin/ParticipantsTeams.tsx',
  'pages/admin/AdminPasswordReset.tsx',
]

// Path-shaped needles carry the closing quote of an import specifier so an
// innocent future sibling (an `/admin/data-export` route, an
// `admin/dataExport` module, an `EventConfigurator` component) cannot trip
// the pin; the basename needles have no innocent overlap today. Each
// path-shaped needle also carries a twin spelled with the deleted file's real
// extension, so an import written with an explicit extension
// (`from 'admin/store.tsx'`) cannot slip past the quote anchor.
const REMOVED_MODULE_NEEDLES = [
  "admin/data'",
  "admin/data.ts'",
  "admin/store'",
  "admin/store.tsx'",
  "admin/types'",
  "admin/types.ts'",
  "admin/scoring'",
  "admin/scoring.ts'",
  "admin/csv'",
  "admin/csv.ts'",
  'CsvImportWizard',
  'EventConfig',
  'ParticipantsTeams',
  'AdminPasswordReset',
]

function auditPayload() {
  return {
    entries: [
      {
        seq: 41,
        ts: '2026-12-06T09:15:00Z',
        actor_role: 'admin',
        action: 'stage.control',
        entity_type: 'stage',
        entity_id: '33333333-3333-4333-8333-333333333333',
        details: { action: 'start' },
      },
    ],
  }
}

function healthPayload() {
  return {
    databases: { app: 'up', gt: 'up' },
    jobs: { queued: 1, dead: 0 },
    oldest_queued_job_age_s: 4,
    outbox: { depth: 0 },
    review_backlog: 0,
    open_disputes: 0,
    profile: 'dev',
    environment: 'development',
    runner_enabled: false,
    ai_assessment_enabled: false,
  }
}

function executionHealthPayload() {
  return {
    capacity: {
      global: 'open',
      rows: [
        {
          scope: 'global',
          key: 'default',
          state: 'open',
          reason: null,
          laptop_capacity_slots: 4,
          fallback_healthy: true,
          official_reserve: 2,
          last_transition_at: null,
        },
      ],
    },
    queue: { by_priority: { official: { count: 1, oldest_created_at: null } }, oldest_queued_age_s: 5 },
    workers: [
      { worker_id: 'worker-1', vm_role: 'laptop', compute_state: 'active', execution_slots: 2, last_heartbeat_at: null },
    ],
    fallback_slot: null,
  }
}

function toolchainsPayload() {
  return {
    toolchains: [
      {
        toolchain_profile_id: 'tp-1',
        toolchain_id: 'tc-1',
        architecture: 'x86_64',
        status: 'verified',
        wall_limit_official_s: 120,
        wall_limit_practice_s: 60,
        base_image_digest_verified: true,
      },
    ],
  }
}

function staffDirectoryPayload() {
  return {
    users: [
      {
        id: '22222222-2222-4222-8222-222222222222',
        email: 'reviewer.one@staff.invalid',
        name: 'Reviewer One',
        role: 'reviewer',
        created_at: '2026-12-01T09:00:00Z',
        last_login_at: null,
        active_sessions: 1,
        sessions: [
          { id: 's-1', created_at: '2026-12-01T09:00:00Z', last_seen_at: '2026-12-06T09:00:00Z', device: 'test device' },
        ],
      },
    ],
    total: 1,
  }
}

function announcementsPayload() {
  return {
    event_id: '11111111-1111-4111-8111-111111111111',
    announcements: [
      {
        id: 'a-1',
        severity: 'warning',
        audience: 'staff',
        author: 'Operations',
        body: 'Stage start moved by ten minutes; countdowns resync automatically.',
        created_at: '2026-12-06T09:00:00Z',
      },
    ],
    next_cursor: null,
  }
}

test('the demo-store modules and twin pages stay deleted from the tree', async () => {
  for (const rel of REMOVED_FILES) {
    assert.ok(!existsSync(join(SRC_ROOT, rel)), `${rel} must stay deleted; the admin console reads the API only`)
  }
})

test('no source file may reference the deleted demo-store modules or twin pages', async () => {
  const refs = await grepSrc(REMOVED_MODULE_NEEDLES)
  assert.deepEqual(refs, [], 'no source file may reference the removed demo-store family')
})

test('the legacy workspace storage key survives only as the shell purge', async () => {
  const hits = await grepSrc(['bhctf.admin.workspace'])
  assert.equal(hits.length, 1, `the legacy mock-store key must appear only in the shell purge, saw: ${hits.join('; ')}`)
  assert.ok(hits[0].includes('AdminShell.tsx'), 'the only allowed hit is AdminShell.tsx (purgeLegacyWorkspace)')
  const shellSrc = await readFile(SHELL_SRC, 'utf8')
  assert.ok(/removeItem\(/.test(shellSrc), 'the shell must remove the legacy key, never read it')
  assert.ok(!/getItem\([^)]*bhctf\.admin\.workspace/.test(shellSrc), 'the legacy key must never be read back')
})

test('the old /admin/event-config route mounts the real Setup page', async () => {
  const appSrc = await readFile(APP_SRC, 'utf8')
  assert.ok(
    /<Route\b[^>]*path=["']event-config["'][^>]*element=\{[^}]*<AdminSetup\s*\/>[^}]*\}/.test(appSrc),
    'the compatibility route must serve the API-backed Setup page',
  )
})

test('every sidebar target in AdminShell is a route StaffApp.tsx mounts', async () => {
  const appSrc = await readFile(APP_SRC, 'utf8')
  const shellSrc = await readFile(SHELL_SRC, 'utf8')
  // Collect the sidebar NavItem targets (to: '/admin/...') from the shell.
  const targets = [...shellSrc.matchAll(/to:\s*["']\/admin(\/[^"']*)?["']/g)].map((m) => m[1] ?? '')
  assert.ok(targets.length >= 8, `the sidebar lists its nav targets, saw: ${targets.join(', ')}`)
  for (const target of targets) {
    if (target === '') {
      assert.ok(/<Route\s+index\s+element=/.test(appSrc), 'the /admin index route must exist for the Overview link')
      continue
    }
    const suffix = target.replace(/^\//, '')
    assert.ok(
      new RegExp(`path=["']${suffix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}["']`).test(appSrc),
      `the sidebar link /admin${target} must have a mounted route (path="${suffix}") in StaffApp.tsx`,
    )
  }
})

test('Overview renders audit and health from the API with no sample-store markers', async () => {
  const { load, stop } = await startHarness()
  try {
    const Overview = (await load('/src/pages/admin/Overview.tsx')).default
    const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
    const calls = mockFetch([
      { match: '/v1/admin/events?limit=200', body: { events: [], requestId: 0 } },
      { match: '/v1/admin/audit?limit=12', body: auditPayload() },
      { match: '/v1/admin/system/health', body: healthPayload() },
    ])
    const { html } = await renderWithQueries({
      load,
      // PR #110/#111 contract: useSelectedEvent throws without its provider,
      // so the page renders inside the real provider (effects never run under
      // SSR, so the selection stays unresolved and the tiles stay empty).
      element: createElement(SelectedEventProvider, null, createElement(Overview)),
      queries: [
        { key: ['admin-events'], path: '/v1/admin/events?limit=200' },
        { key: ['admin-audit', 'overview', 12], path: '/v1/admin/audit?limit=12' },
        { key: ['admin-health'], path: '/v1/admin/system/health' },
      ],
      routerPath: '/admin',
    })
    assert.ok(html.includes('Admin control room'), 'the overview heading renders')
    assert.ok(html.includes('stage.control'), 'the audit trail renders the real staff action')
    assert.ok(html.includes('development'), 'the server health panel renders the reported environment')
    assert.ok(html.includes('No event yet'), 'the no-event empty state renders instead of placeholder data')
    // Every event-scoped tile reads /v1/admin/events/{id}/live, which stays
    // disabled without a selected event: the tiles show the loading ellipsis,
    // never invented counts.
    assert.ok(!html.includes('Sample'), 'no sample-store wording may render')
    assert.ok(!html.includes('demo-banner'), 'no demo banner may render')
    assertQueryContract(
      await readFile(OVERVIEW_SRC, 'utf8'),
      [
        { key: "'admin-audit'", url: '/v1/admin/audit?limit=12' },
        { key: "'admin-health'", url: '/v1/admin/system/health' },
      ],
      'pages/admin/Overview.tsx',
    )
    // The ['admin-events'] prefetch above feeds the shared provider, not the
    // page, so pin the provider's own queryFn literals too: without this pin,
    // a drifted key or URL would silently stop matching the fixture and the
    // page would still render its unresolved-selection state here.
    assertQueryContract(
      await readFile(SELECTED_EVENT_SRC, 'utf8'),
      [{ key: "'admin-events'", url: '/v1/admin/events?' }],
      'admin/SelectedEvent.tsx',
    )
    assert.deepEqual(
      calls.map((c) => c.path).sort(),
      ['/v1/admin/audit?limit=12', '/v1/admin/events?limit=200', '/v1/admin/system/health'],
      'only the prefetched API routes are requested',
    )
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Infrastructure renders only real health, execution and toolchain signals', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
    const Infrastructure = (await load('/src/pages/admin/Infrastructure.tsx')).default
    const calls = mockFetch([
      { match: '/v1/admin/events?limit=200', body: { events: [], requestId: 0 } },
      { match: '/v1/admin/system/health', body: healthPayload() },
      { match: '/v1/admin/execution/health', body: executionHealthPayload() },
      { match: '/v1/admin/execution/toolchains', body: toolchainsPayload() },
    ])
    const { html } = await renderWithQueries({
      load,
      // Same provider contract as the Overview test above: the page renders
      // inside the real SelectedEventProvider; SSR keeps the selection
      // unresolved, so the live-ops panel stays in its loading state.
      element: createElement(
        AuthProvider,
        null,
        createElement(SelectedEventProvider, null, createElement(Infrastructure)),
      ),
      queries: [
        { key: ['admin-events'], path: '/v1/admin/events?limit=200' },
        { key: ['admin-health'], path: '/v1/admin/system/health' },
        { key: ['admin-execution-health'], path: '/v1/admin/execution/health' },
        { key: ['admin-execution-toolchains'], path: '/v1/admin/execution/toolchains' },
      ],
      routerPath: '/admin/infrastructure',
    })
    assert.ok(html.includes('Infrastructure'), 'the page heading renders')
    assert.ok(html.includes('never fabricates host metrics'), 'the honest no-telemetry copy renders')
    assert.ok(html.includes('development'), 'system health renders the server-reported environment')
    assert.ok(html.includes('Global capacity'), 'execution health renders the capacity state')
    assert.ok(html.includes('worker-1'), 'the worker row renders from the API payload')
    assert.ok(html.includes('x86_64'), 'the toolchain row renders from the API payload')
    assert.ok(!html.includes('Network activity'), 'the old demo network chart must not render')
    assert.ok(!html.includes('Sample'), 'no sample-store wording may render')
    assert.ok(!html.includes('demo-banner'), 'no demo banner may render')
    assertQueryContract(
      await readFile(INFRA_SRC, 'utf8'),
      [
        { key: "'admin-execution-health'", url: '/v1/admin/execution/health' },
        { key: "'admin-execution-toolchains'", url: '/v1/admin/execution/toolchains' },
      ],
      'pages/admin/Infrastructure.tsx',
    )
    // Same provider pin as the Overview test: the ['admin-events'] prefetch
    // is fixture-owned, so the provider's real queryFn literals are pinned.
    assertQueryContract(
      await readFile(SELECTED_EVENT_SRC, 'utf8'),
      [{ key: "'admin-events'", url: '/v1/admin/events?' }],
      'admin/SelectedEvent.tsx',
    )
    assert.deepEqual(
      calls.map((c) => c.path).sort(),
      [
        '/v1/admin/events?limit=200',
        '/v1/admin/execution/health',
        '/v1/admin/execution/toolchains',
        '/v1/admin/system/health',
      ],
      'only the prefetched API routes are requested',
    )
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Staff Accounts renders the real staff directory with no sample markers', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const AdminAccounts = (await load('/src/pages/admin/AdminAccounts.tsx')).default
    const directoryPath = '/v1/admin/users?role=staff&limit=50&offset=0'
    const calls = mockFetch([{ match: directoryPath, body: staffDirectoryPayload() }])
    const { html } = await renderWithQueries({
      load,
      element: createElement(AuthProvider, null, createElement(AdminAccounts)),
      queries: [{ key: ['admin-users', 'staff'], path: directoryPath, infinite: true, initialPageParam: 0 }],
      routerPath: '/admin/admins',
    })
    assert.ok(html.includes('Staff Accounts'), 'the page heading renders')
    assert.ok(html.includes('reviewer.one@staff.invalid'), 'the directory row renders the API email')
    assert.ok(html.includes('Reviewer One'), 'the directory row renders the API name')
    assert.ok(html.includes('never'), 'a never-logged-in account renders the API null honestly')
    assert.ok(!html.includes('One-time token'), 'the removed fake reset-token flow must not render')
    assert.ok(!html.includes('Sample'), 'no sample-store wording may render')
    assertQueryContract(
      await readFile(ACCOUNTS_SRC, 'utf8'),
      [{ key: "'admin-users'", url: '/v1/admin/users?role=staff&limit=50&offset=' }],
      'pages/admin/AdminAccounts.tsx',
    )
    assert.deepEqual(calls.map((c) => c.path), [directoryPath], 'only the directory route is requested')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Notification Centre renders the real announcements feed with no sample markers', async () => {
  const { load, stop } = await startHarness({ exposeSelectedEventContext: true })
  try {
    const NotificationCentre = (await load('/src/pages/admin/NotificationCentre.tsx')).default
    // F-06 (audit): the staff feed addresses the console's SELECTED event
    // explicitly now — the endpoint resolves the tenant's latest ACTIVE event
    // when no event_id is sent, which 404'd for the whole preparation phase
    // and ignored multi-event selection. The fixture renders the page with a
    // controlled selected event (event still in `configured`) and pins the
    // feed URL carrying the event_id parameter.
    const eventId = '11111111-1111-4111-8111-111111111111'
    const selectedEvent = {
      id: eventId,
      name: 'Demo Event',
      slug: 'demo-event',
      status: 'configured',
      config_version: 1,
      timezone: 'UTC',
    }
    const SelectedEventContext = exposedSelectedEventContext()
    const selectedEventValue = {
      events: [selectedEvent],
      event: selectedEvent,
      eventId,
      setEventId: () => {},
      selectCreatedEvent: () => {},
      isLoading: false,
      isError: false,
      error: null,
      refetch: async () => {},
    }
    const feedPath = `/v1/announcements?limit=50&event_id=${eventId}`
    const calls = mockFetch([{ match: feedPath, body: announcementsPayload() }])
    const { html } = await renderWithQueries({
      load,
      element: createElement(
        SelectedEventContext.Provider,
        { value: selectedEventValue },
        createElement(NotificationCentre),
      ),
      queries: [{ key: ['staff-announcements', eventId, 50], path: feedPath }],
      routerPath: '/admin/notifications',
    })
    assert.ok(html.includes('Notification Centre'), 'the page heading renders')
    assert.ok(html.includes('countdowns resync automatically'), 'the announcement body renders from the API')
    assert.ok(html.includes('staff'), 'the audience chip renders from the API')
    assert.ok(html.includes('warning'), 'the severity chip renders from the API')
    assert.ok(html.includes('read-state is kept locally in this browser'), 'the local read-state affordance stays disclosed')
    assert.ok(!html.includes('Sample'), 'no sample-store wording may render')
    assertQueryContract(
      await readFile(ANNOUNCEMENTS_HOOK_SRC, 'utf8'),
      [{ key: "'staff-announcements'", url: '&event_id=' }],
      'admin/useStaffAnnouncements.ts',
    )
    assert.deepEqual(calls.map((c) => c.path), [feedPath], 'only the selected-event announcements feed is requested')
  } finally {
    unmockFetch()
    clearExposedSelectedEventContext()
    await stop()
  }
})
