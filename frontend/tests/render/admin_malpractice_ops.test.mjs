// Render tests for the W4-D malpractice rewire (pages/admin/Malpractice.tsx):
// the incident workflow is now driven by the real API
// (backend/app/routers/admin_malpractice.py) instead of the local demo store.
// Asserts the real GET wiring (event types, filtered incident list, teams
// filter source, incident detail with events and notes), the status machine
// offered to the operator, the role/step-up gates that mirror the backend
// (organizer reads and writes; penalty is admin + step-up + confirm), the
// exact POST/PATCH paths and bodies the controls send, and that no
// sample-store marker survives anywhere on the page.

import { test } from 'node:test'
import { createElement } from 'react'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, assert } from './harness.mjs'

const EVENT_ID = '11111111-1111-4111-8111-111111111111'
const INCIDENT_ID = '44444444-4444-4444-8444-444444444444'
const TEAM_A = '22222222-2222-4222-8222-222222222222'
const STAGE_MAIN = '33333333-3333-4333-8333-333333333333'

function hasText(html, text) {
  const re = new RegExp(
    text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/ /g, '(?:\\s*<!--\\s*-->\\s*|\\s+)'),
  )
  return re.test(html)
}

function eventTypesPayload() {
  return {
    types: [
      { value: 'clipboard_copy', label: 'Clipboard copy' },
      { value: 'clipboard_paste', label: 'Clipboard paste' },
      { value: 'ctrl_c', label: 'Ctrl+C' },
      { value: 'ctrl_v', label: 'Ctrl+V' },
      { value: 'ctrl_shift_i', label: 'Ctrl+Shift+I' },
      { value: 'repeated_suspicious_activity', label: 'Repeated suspicious activity' },
      { value: 'admin_warning', label: 'Admin-issued warning' },
      { value: 'other', label: 'Other configured interaction' },
    ],
  }
}

function teamsPayload() {
  return { teams: [{ id: TEAM_A, name: 'Team Marina', member_count: 2 }] }
}

function incidentsPayload() {
  return {
    incidents: [
      {
        id: INCIDENT_ID,
        eventId: EVENT_ID,
        teamId: TEAM_A,
        teamName: 'Team Marina',
        participantId: '55555555-5555-4555-8555-555555555555',
        participantName: 'Asha Verma',
        type: 'clipboard_paste',
        timestamp: '2026-12-06T10:30:00Z',
        roundId: STAGE_MAIN,
        roundName: 'Main round',
        severity: 'medium',
        status: 'under_review',
        warningIssued: false,
        penaltyApplied: false,
        details: { detail: 'pasted 300 characters', metadata: { length: 300 } },
      },
      {
        id: '66666666-6666-4666-8666-666666666666',
        eventId: EVENT_ID,
        teamId: TEAM_A,
        teamName: 'Team Marina',
        participantId: null,
        participantName: null,
        type: 'ctrl_shift_i',
        timestamp: '2026-12-06T09:58:00Z',
        roundId: STAGE_MAIN,
        roundName: 'Main round',
        severity: 'high',
        status: 'new',
        warningIssued: true,
        penaltyApplied: false,
        details: { detail: '', metadata: {} },
      },
    ],
    total: 2,
    limit: 50,
    offset: 0,
  }
}

function incidentDetailPayload() {
  return {
    ...incidentsPayload().incidents[0],
    events: [
      { id: 'ev-1', timestamp: '2026-12-06T10:30:00Z', kind: 'telemetry_received', detail: 'clipboard_paste', actorId: null },
      { id: 'ev-2', timestamp: '2026-12-06T11:00:00Z', kind: 'status_change', detail: 'Status set to under_review by Priya Organiser.', actorId: '55555555-5555-4555-8555-555555555555' },
    ],
    notes: [
      { id: 'n-1', timestamp: '2026-12-06T11:05:00Z', admin: 'Priya Organiser', body: 'Screen recording corroborates the telemetry.' },
    ],
  }
}

function incidentRoutes() {
  return [
    { match: '/v1/admin/malpractice/event-types', body: eventTypesPayload() },
    { match: `/v1/admin/events/${EVENT_ID}/teams`, body: teamsPayload() },
    { match: `/v1/admin/events/${EVENT_ID}/incidents?limit=50`, body: incidentsPayload() },
    { match: `/v1/admin/incidents/${INCIDENT_ID}`, body: incidentDetailPayload() },
  ]
}

function incidentQueries() {
  return [
    { key: ['admin-malpractice-types'], path: '/v1/admin/malpractice/event-types' },
    { key: ['admin-teams', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/teams` },
    { key: ['admin-incidents', EVENT_ID, '', '', '', ''], path: `/v1/admin/events/${EVENT_ID}/incidents?limit=50` },
  ]
}

test('the incidents section renders the real incident list with server-side filters for the organizer', async () => {
  const { load, stop } = await startHarness()
  try {
    const Malpractice = await load('/src/pages/admin/Malpractice.tsx')
    const calls = mockFetch(incidentRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(Malpractice.IncidentsSection, { eventId: EVENT_ID, role: 'organizer' }),
      queries: incidentQueries(),
      routerPath: '/admin/malpractice',
    })

    // Real rows from GET /admin/events/{id}/incidents.
    assert.ok(html.includes('Team Marina'), 'the incident team renders from the API payload')
    assert.ok(html.includes('Asha Verma'), 'the participant name renders')
    assert.ok(html.includes('Clipboard paste'), 'the event type renders with the server label from /admin/malpractice/event-types')
    assert.ok(html.includes('Main round'), 'the incident stage renders')
    assert.ok(hasText(html, 'Showing 2 of 2'), 'the server total renders')
    assert.ok(html.includes('warned'), 'the warningIssued flag renders on the flagged row')

    // Filter selects fed by the real endpoints.
    assert.ok(html.includes('aria-label="Filter by type"'), 'the type filter renders')
    assert.ok(html.includes('aria-label="Filter by team"'), 'the team filter renders')
    assert.ok(html.includes('aria-label="Filter by status"'), 'the status filter renders')
    assert.ok(html.includes('aria-label="Filter by severity"'), 'the severity filter renders')
    assert.ok(html.includes('Ctrl+Shift+I'), 'event-type labels populate the type filter')
    assert.ok(html.includes('auto-refresh 15s'), 'the polling cadence is labeled')

    // No demo-store markers survive the rewire.
    assert.ok(!html.includes('Sample local store'), 'no sample-store disclaimer may render')
    assert.ok(!html.includes('Segfault Saints'), 'no seeded fake team may render')

    // Real wiring: exactly the three section GETs, no extra requests.
    assert.equal(calls.length, 3)
    assert.deepEqual(
      calls.map((c) => c.path).sort(),
      [
        `/v1/admin/events/${EVENT_ID}/incidents?limit=50`,
        `/v1/admin/events/${EVENT_ID}/teams`,
        '/v1/admin/malpractice/event-types',
      ].sort(),
    )
    assert.ok(calls.every((c) => c.method === 'GET'))
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the incidents section stays fail-closed for roles the backend rejects', async () => {
  const { load, stop } = await startHarness()
  try {
    const Malpractice = await load('/src/pages/admin/Malpractice.tsx')
    const calls = mockFetch(incidentRoutes())
    // require_organizer on every incident route: participants and reviewers
    // are 403, so the section renders nothing and fires no request.
    for (const role of ['participant', 'reviewer']) {
      const { html } = await renderWithQueries({
        load,
        element: createElement(Malpractice.IncidentsSection, { eventId: EVENT_ID, role }),
        queries: [],
        routerPath: '/admin/malpractice',
      })
      assert.equal(html, '', `the section must render nothing for role ${role}`)
    }
    assert.equal(calls.length, 0, 'no incident request may leave the browser for an unauthorized role')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the incident detail modal renders events, notes, the status machine and gated controls for an admin', async () => {
  const { load, stop } = await startHarness()
  try {
    const Malpractice = await load('/src/pages/admin/Malpractice.tsx')
    const calls = mockFetch(incidentRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(Malpractice.IncidentDetailModal, { incidentId: INCIDENT_ID, role: 'admin', onClose: () => undefined }),
      queries: [{ key: ['admin-incident', INCIDENT_ID], path: `/v1/admin/incidents/${INCIDENT_ID}` }],
      routerPath: '/admin/malpractice',
    })

    // Detail fields from GET /admin/incidents/{id}.
    assert.ok(html.includes('Incident review'), 'the modal title renders')
    assert.ok(html.includes('Team Marina'), 'the team renders')
    assert.ok(html.includes('Asha Verma'), 'the participant renders')
    assert.ok(html.includes('clipboard_paste'), 'the raw type renders in the detail grid')
    assert.ok(html.includes('telemetry_received'), 'the event trail renders the first event kind')
    assert.ok(html.includes('Status set to under_review by Priya Organiser.'), 'the status_change event detail renders')
    assert.ok(html.includes('Screen recording corroborates the telemetry.'), 'the investigation note renders')
    assert.ok(html.includes('Priya Organiser'), 'the note author renders')

    // Status machine: under_review offers exactly confirmed and dismissed.
    assert.ok(html.includes('>confirmed</button>'), 'the confirmed transition is offered')
    assert.ok(html.includes('>dismissed</button>'), 'the dismissed transition is offered')
    assert.ok(!html.includes('>under review</button>'), 'a same-status transition button must not be offered')
    assert.ok(html.includes('aria-label="Set severity"'), 'the severity control renders alongside transitions')

    // Warning and note controls (organizer-level writes).
    assert.ok(html.includes('Issue warning'), 'the warning control renders')
    assert.ok(html.includes('aria-label="Add note"'), 'the note input renders')

    // Penalty: admin sees the form, the step-up gate and the confirmation copy.
    assert.ok(html.includes('id="pen-amt"'), 'the penalty amount input renders for the admin')
    assert.ok(html.includes('id="pen-reason"'), 'the penalty reason input renders for the admin')
    assert.ok(html.includes('step-up required'), 'the step-up gate hint renders on the penalty section')
    assert.ok(html.includes('Confirm identity for privileged operations'), 'the step-up panel renders')
    assert.ok(
      html.includes('Malpractice penalties append an immutable ledger entry and require a fresh password confirmation.'),
      'the step-up note names the penalty operation',
    )
    assert.ok(html.includes('Requires status confirmed and an attached stage.'), 'the preconditions are documented')
    assert.ok(html.includes('title="Requires identity confirmation above"'), 'the penalty control is disabled until step-up')
    assert.ok(html.includes('reason code MALPRACTICE'), 'the ledger reason code is stated')

    assert.equal(calls.length, 1)
    assert.equal(calls[0].path, `/v1/admin/incidents/${INCIDENT_ID}`)
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the incident detail modal hides the penalty form from organizers (admin-only contract)', async () => {
  const { load, stop } = await startHarness()
  try {
    const Malpractice = await load('/src/pages/admin/Malpractice.tsx')
    mockFetch(incidentRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(Malpractice.IncidentDetailModal, { incidentId: INCIDENT_ID, role: 'organizer', onClose: () => undefined }),
      queries: [{ key: ['admin-incident', INCIDENT_ID], path: `/v1/admin/incidents/${INCIDENT_ID}` }],
      routerPath: '/admin/malpractice',
    })
    assert.ok(
      html.includes('Only administrators can apply a malpractice penalty.'),
      'the organizer is told the penalty is administrator-only',
    )
    assert.ok(!html.includes('id="pen-amt"'), 'no penalty amount input for the organizer')
    assert.ok(!html.includes('id="stepup-pw"'), 'no step-up panel is offered for the organizer penalty')
    assert.ok(html.includes('Issue warning'), 'the organizer keeps the warning control')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the incident write controls call the real endpoints with the documented bodies', async () => {
  const { load, stop } = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const Malpractice = await load('/src/pages/admin/Malpractice.tsx')
    const calls = []
    globalThis.fetch = async (path, init) => {
      calls.push({ path, method: init?.method ?? 'GET', body: init?.body })
      return { ok: true, status: 200, headers: new Map(), json: async () => ({ ok: true, status: 'confirmed', penalty_points: -5, snapshot_refresh_queued: true }) }
    }

    await Malpractice.setIncidentStatus(INCIDENT_ID, 'confirmed')
    assert.equal(calls[0].path, `/v1/admin/incidents/${INCIDENT_ID}/status`)
    assert.equal(calls[0].method, 'PATCH')
    assert.deepEqual(JSON.parse(calls[0].body), { status: 'confirmed' })

    await Malpractice.setIncidentStatus(INCIDENT_ID, 'confirmed', 'high')
    assert.deepEqual(JSON.parse(calls[1].body), { status: 'confirmed', severity: 'high' })

    await Malpractice.postIncidentNote(INCIDENT_ID, 'Checked the recording.')
    assert.equal(calls[2].path, `/v1/admin/incidents/${INCIDENT_ID}/notes`)
    assert.equal(calls[2].method, 'POST')
    assert.deepEqual(JSON.parse(calls[2].body), { body: 'Checked the recording.' })

    await Malpractice.postIncidentWarning(INCIDENT_ID, 'Warning: pasting external code.')
    assert.equal(calls[3].path, `/v1/admin/incidents/${INCIDENT_ID}/warning`)
    assert.equal(calls[3].method, 'POST')
    assert.deepEqual(JSON.parse(calls[3].body), { body: 'Warning: pasting external code.' })

    await Malpractice.postIncidentPenalty(INCIDENT_ID, { amount: 5, reason: 'TEC-901 confirmed paste of solution code' })
    assert.equal(calls[4].path, `/v1/admin/incidents/${INCIDENT_ID}/penalty`)
    assert.equal(calls[4].method, 'POST')
    // PenaltyIn demands confirm:true; the console always sends it.
    assert.deepEqual(JSON.parse(calls[4].body), {
      amount: 5,
      reason: 'TEC-901 confirmed paste of solution code',
      confirm: true,
    })

    // Step-up rejection: the envelope class every control surfaces through
    // adminErrorText, with needsStepUp resetting the elevation window.
    const { needsStepUp, adminErrorText } = await load('/src/components/StepUp.tsx')
    globalThis.fetch = async () => ({
      ok: false,
      status: 403,
      headers: new Map(),
      json: async () => ({
        error: { code: 'ADMIN_STEP_UP_REQUIRED', message: 'Confirm your password to continue.', request_id: 'req-1', details: {} },
      }),
    })
    try {
      await Malpractice.postIncidentPenalty(INCIDENT_ID, { amount: 5, reason: 'TEC-901 confirmed paste of solution code' })
      assert.fail('the penalty control must reject on step-up')
    } catch (err) {
      assert.ok(needsStepUp(err), 'the error is recognized as a step-up demand')
      assert.ok(adminErrorText(err).includes('Confirm your password to continue.'), 'the backend message surfaces')
    }

    // Idempotency conflict on a second penalty for the same incident.
    globalThis.fetch = async () => ({
      ok: false,
      status: 409,
      headers: new Map(),
      json: async () => ({
        error: { code: 'IDEMPOTENCY_CONFLICT', message: 'A penalty was already applied to this incident.', request_id: 'req-2', details: {} },
      }),
    })
    try {
      await Malpractice.postIncidentPenalty(INCIDENT_ID, { amount: 5, reason: 'TEC-901 confirmed paste of solution code' })
      assert.fail('the penalty control must reject on an idempotency conflict')
    } catch (err) {
      assert.ok(adminErrorText(err).includes('A penalty was already applied to this incident.'), 'the conflict message surfaces')
    }
  } finally {
    globalThis.fetch = savedFetch
    await stop()
  }
})

test('the audit tab renders the real server audit trail scoped to incident and scoring actions', async () => {
  const { load, stop } = await startHarness()
  try {
    const Malpractice = await load('/src/pages/admin/Malpractice.tsx')
    const calls = mockFetch([
      {
        match: '/v1/admin/audit?limit=100',
        body: {
          entries: [
            { seq: 42, ts: '2026-12-06T11:30:00Z', actor_role: 'admin', action: 'malpractice.penalty_applied', entity_type: 'incident', entity_id: INCIDENT_ID, request_id: 'req-9' },
            { seq: 41, ts: '2026-12-06T11:00:00Z', actor_role: 'organizer', action: 'incident.warning_issued', entity_type: 'incident', entity_id: INCIDENT_ID, request_id: 'req-8' },
            { seq: 40, ts: '2026-12-06T10:00:00Z', actor_role: 'admin', action: 'auth.login', entity_type: 'user', entity_id: TEAM_A, request_id: 'req-7' },
          ],
          next_cursor: null,
          total: 3,
        },
      },
    ])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Malpractice.IncidentAuditSection),
      queries: [{ key: ['admin-audit', 100], path: '/v1/admin/audit?limit=100' }],
      routerPath: '/admin/malpractice',
    })
    assert.ok(html.includes('Related audit trail'), 'the audit panel heading renders')
    assert.ok(html.includes('malpractice.penalty_applied'), 'the penalty audit action renders')
    assert.ok(html.includes('incident.warning_issued'), 'the warning audit action renders')
    assert.ok(!html.includes('>auth.login</td>'), 'unrelated actions are filtered out of the incident scope by default')
    assert.equal(calls.length, 1)
    assert.equal(calls[0].path, '/v1/admin/audit?limit=100')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the page mounts its sections fail-closed until the session role and event are known', async () => {
  const { load, stop } = await startHarness()
  try {
    const AdminMalpractice = (await load('/src/pages/admin/Malpractice.tsx')).default
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const calls = mockFetch([
      ...incidentRoutes(),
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
      element: createElement(AuthProvider, null, createElement(AdminMalpractice)),
      queries: [{ key: ['admin-events'], path: '/v1/admin/events' }],
      routerPath: '/admin/malpractice',
    })
    assert.ok(html.includes('Malpractice and incidents'), 'the page heading renders')
    assert.ok(html.includes('Select event'), 'the event picker renders')
    assert.ok(!html.includes('Team Marina'), 'no incident row renders before an event and role are known')
    assert.ok(!html.includes('Server audit entries for incident'), 'the audit tab content does not render before selection')
    assert.equal(calls.length, 1, 'only the events list is requested')
    assert.equal(calls[0].path, '/v1/admin/events')
  } finally {
    unmockFetch()
    await stop()
  }
})
