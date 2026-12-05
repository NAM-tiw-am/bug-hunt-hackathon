// Client-render tier: the Setup page time-adjustment flow (F-02, control
// panel audit). The audit found three defects that compounded into a form
// that could never succeed:
//   1. the payload omitted the backend-required free-text `reason` field,
//   2. the delta input advertised ±86400 while the server caps at ±3600,
//   3. the step-up panel rendered for admins only, so an organizer had no
//      way to satisfy the endpoint's step-up requirement on this page.
// This suite drives the REAL page through the real handlers: the event
// auto-selects, the operator elevates through the on-page panel, fills the
// audit reason, submits, and the recorded wire body is the assertion — the
// exact gap (no test drove a full request cycle for this form) that let the
// defect ship behind green render tests.

import { test } from 'node:test'
import { startHarness, exposedAuthContext, clearExposedAuthContext, authValue, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, submit, type, flush, act, React } from './setup.mjs'

const EVENT_ID = '22222222-2222-4222-8222-222222222222'
const STAGE_ID = '33333333-3333-4333-8333-333333333333'
const PARTICIPANT_ID = '44444444-4444-4444-8444-444444444444'

const ORGANIZER = {
  id: '99999999-9999-4999-8999-999999999999',
  email: 'organizer@staff.invalid',
  name: 'Event Organizer',
  role: 'organizer',
  team: null,
  rules_accepted: true,
  rules_version: 1,
}

const EVENT = {
  id: EVENT_ID,
  name: 'Demo Event',
  slug: 'demo-event',
  status: 'configured',
  config_version: 3,
  timezone: 'UTC',
  created_at: '2026-12-01T09:00:00Z',
}

const EVENTS_PATH = '/v1/admin/events?limit=200'
const LIVE_PATH = `/v1/admin/events/${EVENT_ID}/live`
const TEAMS_PATH = `/v1/admin/events/${EVENT_ID}/teams`
const PARTICIPANTS_PATH = `/v1/admin/events/${EVENT_ID}/participants?limit=500`
const CONFIG_PATH = `/v1/admin/events/${EVENT_ID}/config/revisions`
const STEP_UP_PATH = '/v1/auth/step-up'
const ADJUST_PATH = `/v1/admin/events/${EVENT_ID}/time-adjustment`

function livePayload() {
  return {
    event_id: EVENT_ID,
    stages: [{ id: STAGE_ID, name: 'Level 1', kind: 'main', status: 'live' }],
  }
}

function participantsPage() {
  return {
    participants: [
      {
        id: PARTICIPANT_ID,
        email: 'p1.team1@demo.invalid',
        name: 'Participant One',
        role: 'participant',
        team_id: '55555555-5555-4555-8555-555555555555',
        team_name: 'Team 1',
        password_set: true,
        created_at: '2026-12-01T09:00:00Z',
      },
    ],
    next_cursor: null,
    total: 1,
    limit: 500,
    offset: 0,
  }
}

function configPayload() {
  return { config_version: 1, current_config: {}, revisions: [] }
}

function routes() {
  return [
    { url: EVENTS_PATH, method: 'GET', body: { events: [EVENT], next_cursor: null } },
    { url: LIVE_PATH, method: 'GET', body: livePayload() },
    { url: TEAMS_PATH, method: 'GET', body: { teams: [] } },
    { url: PARTICIPANTS_PATH, method: 'GET', body: participantsPage() },
    { url: CONFIG_PATH, method: 'GET', body: configPayload() },
    { url: STEP_UP_PATH, method: 'POST', body: { ok: true, valid_until: new Date(Date.now() + 120_000).toISOString() } },
    { url: ADJUST_PATH, method: 'POST', body: { ok: true } },
  ]
}

async function waitFor(predicate, message, budgetMs = 8000) {
  const deadline = Date.now() + budgetMs
  while (Date.now() < deadline) {
    await flush()
    if (predicate()) return
    // Idle sleeps stay inside act: the page's 1 Hz step-up clock keeps
    // ticking on real timers while the test waits.
    await act(async () => { await new Promise((r) => setTimeout(r, 5)) })
  }
  assert.fail(message)
}

/** Mount the real AdminSetup as an organizer through the real auth context
 * and the real SelectedEventProvider (the event auto-selects). */
async function mountSetup(load) {
  const AdminSetup = (await load('/src/pages/admin/Setup.tsx')).default
  const { SelectedEventProvider } = await load('/src/admin/SelectedEvent.tsx')
  const element = React.createElement(
    exposedAuthContext().Provider,
    { value: authValue(ORGANIZER) },
    React.createElement(SelectedEventProvider, null, React.createElement(AdminSetup)),
  )
  return mountPage(element, { queryClient: makeQueryClient() })
}

const submitButton = (page) => page.$$('button').find((b) => b.textContent.trim() === 'Record time adjustment')

test('an organizer elevates on the Setup page and the time-adjustment submit sends the payload the backend accepts', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    const calls = installFetchStub(routes())
    const page = await mountSetup(load)
    try {
      // The event auto-selects and the stage list reaches the time-adjustment
      // form (Select stage option + the one stubbed stage).
      await waitFor(
        () => page.$('#time-stage')?.options?.length === 2,
        'the stage list should populate the time-adjustment selector',
      )

      // F-02 pin 2: the delta bounds match the server's ±3600 cap.
      assert.equal(page.$('#time-delta').getAttribute('max'), '3600', 'the delta input must not advertise more than the server accepts')
      assert.equal(page.$('#time-delta').getAttribute('min'), '-3600')

      // F-02 pin 3: the step-up panel renders on this page for an organizer.
      assert.ok(page.$('form[aria-label="Step-up confirmation"]'), 'the elevation control must be reachable for an organizer on the Setup page')
      assert.ok(submitButton(page), 'the submit control renders')
      assert.ok(submitButton(page).disabled, 'the submit stays disabled before identity confirmation')

      // Elevate through the page's own panel.
      await type(page.$('#stepup-pw'), 'Dev-only!Passw0rd!')
      await submit(page.$('form[aria-label="Step-up confirmation"]'))

      // F-02 pin 1: the free-text audit reason is a real, required field on
      // the form — the submit also stays disabled while it is too short.
      const reasonInput = page.$('#time-reason-text')
      assert.ok(reasonInput, 'the free-text reason input renders')
      await type(reasonInput, 'Network outage in hall B')

      await waitFor(() => submitButton(page).disabled === false, 'the submit should unlock after step-up and a valid reason')

      await submit(page.$('#time-delta').closest('form'))

      const posted = calls.find((c) => c.url === ADJUST_PATH && c.method === 'POST')
      assert.ok(posted, 'the time-adjustment POST fires')
      assert.deepEqual(JSON.parse(posted.body), {
        stage_id: STAGE_ID,
        delta_seconds: 300,
        reason_code: 'OUTAGE',
        reason: 'Network outage in hall B',
        user_id: null,
      })
      assert.ok(
        !calls.some((c) => c.url === ADJUST_PATH && c.method === 'POST' && c !== posted),
        'exactly one adjustment POST fires',
      )
    } finally {
      await page.unmount()
      uninstallFetchStub()
    }
  } finally {
    stop()
    clearExposedAuthContext()
  }
})

test('without elevation the submit never reaches the wire', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    const calls = installFetchStub(routes())
    const page = await mountSetup(load)
    try {
      await waitFor(
        () => page.$('#time-stage')?.options?.length === 2,
        'the stage list should populate the time-adjustment selector',
      )
      await type(page.$('#time-reason-text'), 'Un-elevated attempt')
      await submit(page.$('#time-delta').closest('form'))
      await flush()
      assert.ok(
        !calls.some((c) => c.url === ADJUST_PATH),
        'no time-adjustment request may fire before the identity confirmation',
      )
    } finally {
      await page.unmount()
      uninstallFetchStub()
    }
  } finally {
    stop()
    clearExposedAuthContext()
  }
})
