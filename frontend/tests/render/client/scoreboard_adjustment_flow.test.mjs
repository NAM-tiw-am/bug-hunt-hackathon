// Client-render tier: the Scoreboard manual adjustment flow (PDF-MAJ-5).
// Unlike the SSR suites (which prefetch with a test-owned queryFn and never
// fire an event), this suite mounts the real AdjustmentSection in a happy-dom
// document, lets the component's REAL useQuery queries fetch through the
// fetch stub at the HTTP seam, and drives the operator's real handlers:
// typing into the controlled inputs, submitting the step-up panel, and
// submitting the adjustment form. Assertions are the recorded wire log (the
// component's own mutation calls) plus the rendered notice/error banners.
//
// Two paths of the PDF-MAJ-5 finding:
//   - the blocked path: without a fresh step-up confirmation the submit is
//     refused client-side with the step-up message and NO adjustment POST is
//     recorded (PDF-MIN-13's in-path elevation re-check, exercised for real);
//   - the happy path: after the real /v1/auth/step-up POST (its response
//     drives the elevation window), the append POST carries the documented
//     body and the success notice renders — including the
//     snapshot_refresh_queued outcome text, the real trigger of the notice
//     (PDF-MIN-27).

import { test } from 'node:test'
import { startHarness, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, click, submit, type, flush, win, React } from './setup.mjs'

const EVENT_ID = '11111111-1111-4111-8111-111111111111'
const STAGE_MAIN = '33333333-3333-4333-8333-333333333333'
const TEAM_A = '22222222-2222-4222-8222-222222222222'
const TEAM_B = '88888888-8888-4888-8888-888888888888'
const REASON = 'TEC-104 double-counted repair on the published board'

function livePayload() {
  return {
    teams: 2,
    participants_online_estimate: 3,
    submission_counts: { received: 3, matched_auto: 1 },
    job_queue: { oldest_queued_age_s: 0, dead_letters: 0 },
    review_backlog: 1,
    stages: [
      { id: STAGE_MAIN, name: 'Main round', kind: 'main', ordinal: 1, status: 'released', starts_at: null, ends_at: null, results_published_at: '2026-12-06T12:05:00Z', config: {} },
    ],
    health: { database_app: 'up', database_gt: 'up', clock: null },
    kill_switches: {},
  }
}

function baseRoutes({ refreshQueued = true } = {}) {
  return [
    { url: `/v1/admin/events/${EVENT_ID}/live`, method: 'GET', body: livePayload() },
    {
      url: `/v1/admin/events/${EVENT_ID}/teams`,
      method: 'GET',
      body: {
        teams: [
          { id: TEAM_A, name: 'Team Marina', member_count: 2 },
          { id: TEAM_B, name: 'Team Harbor', member_count: 1 },
        ],
      },
    },
    {
      url: '/v1/auth/step-up',
      method: 'POST',
      body: { ok: true, valid_until: new Date(Date.now() + 5 * 60_000).toISOString() },
    },
    {
      url: '/v1/admin/adjustments',
      method: 'POST',
      body: { ok: true, snapshot_refresh_queued: refreshQueued },
    },
  ]
}

test('AdjustmentSection: adjustment without step-up is refused in-path with no POST (blocked path)', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const calls = installFetchStub(baseRoutes())
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(Scoreboard.AdjustmentSection, { eventId: EVENT_ID, role: 'admin' }), {
      queryClient: qc,
      path: '/admin/scoreboard',
    })
    try {
      // Wait for the component's own live/teams queries (which fetch through
      // the real queryFns against the stub) to settle and the form to appear.
      for (let i = 0; i < 50 && page.$('#adj-stage') === null; i++) await flush()
      assert.ok(page.$('#adj-stage'), 'the stage select renders from the live query')
      assert.ok(page.$('#adj-team'), 'the team select renders from the teams query')

      await type(page.$('#adj-points'), '2.50')
      await type(page.$('#adj-reason'), REASON)

      // Enter-key style submit: the form's onSubmit runs apply(), whose
      // in-path elevation check refuses before any request is built.
      await submit(page.$('form[aria-label="Manual score adjustment"]'))

      const alert = page.$('[role="alert"]')
      assert.ok(alert, 'the refusal renders as an alert banner')
      assert.match(
        alert.textContent,
        /Confirm your password in the step-up panel before appending a manual adjustment\./,
        'the step-up refusal message renders',
      )
      assert.equal(
        calls.filter((c) => c.url === '/v1/admin/adjustments').length,
        0,
        'NO adjustment POST may be recorded without the step-up elevation',
      )
      assert.equal(
        page.text().includes('Manual adjustment appended to the score ledger.'),
        false,
        'no success notice renders on the blocked path',
      )
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})

test('AdjustmentSection: step-up then append POSTs the documented body and renders the notice (happy path)', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const calls = installFetchStub(baseRoutes())
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(Scoreboard.AdjustmentSection, { eventId: EVENT_ID, role: 'admin' }), {
      queryClient: qc,
      path: '/admin/scoreboard',
    })
    try {
      for (let i = 0; i < 50 && page.$("#adj-stage") === null; i++) await flush()

      // Step up through the component's own panel: type the password and
      // submit its form; the component POSTs /v1/auth/step-up and opens the
      // elevation window from the response's valid_until.
      await type(page.$('#stepup-pw'), 'Dev-only!Passw0rd!')
      await submit(page.$('form[aria-label="Step-up confirmation"]'))

      const stepUpPosts = calls.filter((c) => c.url === '/v1/auth/step-up')
      assert.equal(stepUpPosts.length, 1, 'the step-up panel POSTs the real endpoint once')
      assert.deepEqual(JSON.parse(stepUpPosts[0].body), { password: 'Dev-only!Passw0rd!' })
      assert.ok(page.text().includes('Identity confirmed'), 'the elevation banner renders after the step-up POST')

      // Fill the adjustment form: defaults come from the live/teams queries.
      await type(page.$('#adj-points'), '2.50')
      await type(page.$('#adj-reason'), REASON)

      // Two-step confirm control: arm ("Append adjustment"), then confirm.
      await click(page.$$('button').find((b) => b.textContent === 'Append adjustment'))
      await click(page.$$('button').find((b) => b.textContent === 'Confirm adjustment'))

      const posts = calls.filter((c) => c.url === '/v1/admin/adjustments')
      assert.equal(posts.length, 1, 'exactly one adjustment POST left the browser')
      assert.deepEqual(JSON.parse(posts[0].body), {
        stage_id: STAGE_MAIN,
        team_id: TEAM_A,
        points: 2.5,
        reason: REASON,
      })

      // The success notice: the ledger line plus the snapshot outcome text
      // chosen by the response's snapshot_refresh_queued flag (PDF-MIN-27's
      // real trigger, asserted from the DOM instead of the source string).
      // (The step-up banner is also role="status", so match by content.)
      const notice = page.$$('[role="status"]').find((el) => el.textContent.includes('Manual adjustment appended'))
      assert.ok(notice, 'the success notice renders as a status banner')
      assert.match(notice.textContent, /Manual adjustment appended to the score ledger\./)
      assert.match(notice.textContent, /A public snapshot refresh was queued/)
      assert.equal(page.$('[role="alert"]'), null, 'no error banner renders on the happy path')
      assert.ok(page.$('#adj-points').value === '', 'the points field resets after the append')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})

test('AdjustmentSection: the notice explains the unpublished-stage outcome when no refresh is queued', async () => {
  const { load, stop } = await startHarness()
  try {
    const Scoreboard = await load('/src/pages/admin/Scoreboard.tsx')
    const calls = installFetchStub(baseRoutes({ refreshQueued: false }))
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(Scoreboard.AdjustmentSection, { eventId: EVENT_ID, role: 'admin' }), {
      queryClient: qc,
      path: '/admin/scoreboard',
    })
    try {
      for (let i = 0; i < 50 && page.$("#adj-stage") === null; i++) await flush()
      await type(page.$('#stepup-pw'), 'Dev-only!Passw0rd!')
      await submit(page.$('form[aria-label="Step-up confirmation"]'))
      await type(page.$('#adj-points'), '2.50')
      await type(page.$('#adj-reason'), REASON)
      await click(page.$$('button').find((b) => b.textContent === 'Append adjustment'))
      await click(page.$$('button').find((b) => b.textContent === 'Confirm adjustment'))

      assert.equal(calls.filter((c) => c.url === '/v1/admin/adjustments').length, 1)
      const notice = page.$$('[role="status"]').find((el) => el.textContent.includes('Manual adjustment appended'))
      assert.ok(notice, 'the success notice renders')
      assert.match(notice.textContent, /The stage is not published, so no public snapshot refresh was needed\./)
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})
