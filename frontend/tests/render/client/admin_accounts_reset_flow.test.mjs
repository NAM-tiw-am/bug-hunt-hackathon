// Client-render tier: the staff password-reset flow on AdminAccounts (review
// round 3, m1 — the reset flow previously had no behavioral test; the revoke
// flow did). Mirrors the revoke pins on the reset dialog's own contract:
//   - lapse: the admin steps up, opens the reset confirmation, sets a valid
//     password and leaves the dialog open past the five-minute window. The
//     confirm must disable on the LIVE elevated state (re-read every render),
//     an attempted click must stay silent on the wire, and the dialog must
//     explain why it is disabled;
//   - busy: while the reset POST is in flight the confirm is disabled, so a
//     second click cannot double-submit.
// The server keeps enforcing step-up + authorization independently; these
// pins hold the UI to its own promise that a disabled control never fires.

import { test } from 'node:test'
import { startHarness, exposedAuthContext, clearExposedAuthContext, authValue, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, click, submit, type, flush, act, React } from './setup.mjs'

const DIRECTORY_PATH = '/v1/admin/users?role=staff&limit=50&offset=0'
const RESET_PATH = '/v1/admin/users/22222222-2222-4222-8222-222222222222/password-reset'

const ADMIN = {
  id: '99999999-9999-4999-8999-999999999999',
  email: 'root@staff.invalid',
  name: 'Root Admin',
  role: 'admin',
  team: null,
  rules_accepted: true,
  rules_version: 1,
}

function directoryPayload() {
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

function deferred() {
  let resolve
  const promise = new Promise((r) => { resolve = r })
  return { promise, resolve }
}

async function waitFor(predicate, message, budgetMs = 8000) {
  const deadline = Date.now() + budgetMs
  while (Date.now() < deadline) {
    await flush()
    if (predicate()) return
    await act(async () => { await new Promise((r) => setTimeout(r, 5)) })
  }
  assert.fail(message)
}

const rowResetButton = (page) => page.$$('button').find((b) => b.textContent.trim() === 'Reset password')
const confirmResetButton = (page) => page.$$('button').find((b) => b.textContent.trim() === 'Apply reset')

/** Mount the real AdminAccounts as the admin user through the real AuthContext. */
async function mountAccounts(load) {
  const AdminAccounts = (await load('/src/pages/admin/AdminAccounts.tsx')).default
  const element = React.createElement(
    exposedAuthContext().Provider,
    { value: authValue(ADMIN) },
    React.createElement(AdminAccounts),
  )
  return mountPage(element, { queryClient: makeQueryClient(), path: '/admin/admins' })
}

async function stepUp(page) {
  await type(page.$('#stepup-pw'), 'Dev-only!Passw0rd!')
  await submit(page.$('form[aria-label="Step-up confirmation"]'))
}

test('reset confirmation survives a step-up lapse mid-dialog: disabled, silent on the wire, dialog stays open', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    // The step-up response opens a ~2.5s window: enough to open the dialog,
    // set a valid password and outlive the window without slowing the suite.
    const calls = installFetchStub([
      { url: DIRECTORY_PATH, method: 'GET', body: directoryPayload },
      { url: '/v1/auth/step-up', method: 'POST', body: { ok: true, valid_until: new Date(Date.now() + 2500).toISOString() } },
      { url: RESET_PATH, method: 'POST', body: { ok: true } },
    ])
    const page = await mountAccounts(load)
    try {
      await waitFor(() => rowResetButton(page) != null, 'the staff directory row should render')
      assert.equal(rowResetButton(page).disabled, true, 'before step-up the row Reset control is gated')

      await stepUp(page)
      await waitFor(() => !rowResetButton(page).disabled, 'the row Reset control should enable inside the window')
      await click(rowResetButton(page))

      // The dialog is open; supply a valid (12+) password so the only
      // remaining gate is the live step-up window.
      assert.ok(confirmResetButton(page), 'the reset confirmation dialog opened')
      await type(page.$('#staff-reset-pw'), 'A-Sufficient-Reset-Passw0rd!')
      await waitFor(() => !confirmResetButton(page)?.disabled, 'the confirm should enable with a valid password inside the window')

      // Let the page's 1 Hz step-up clock pass the window. The confirm must
      // disable on the LIVE elevated state, not the one captured at open.
      await waitFor(() => confirmResetButton(page)?.disabled, 'the confirm must disable once the window lapses', 10_000)
      assert.ok(
        page.text().toLowerCase().includes('identity confirmation lapsed'),
        'the dialog explains the lapse instead of disabling without a reason',
      )

      // An attempted confirm on the disabled control must not reach the wire:
      // no POST, no error banner, dialog still open with the password intact.
      await click(confirmResetButton(page))
      assert.equal(calls.filter((c) => c.url === RESET_PATH).length, 0, 'no password-reset POST may leave after the window lapsed')
      assert.ok(page.text().includes('Reset password for reviewer.one@staff.invalid'), 'the dialog stays open; the gate refused, not the server')
      assert.equal(page.$('[role="alert"]'), null, 'no error banner renders: the UI prevented the doomed request')
      assert.ok(!page.text().includes('Password reset for'), 'no success notice may render')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearExposedAuthContext()
    await stop()
  }
})

test('reset confirmation is disabled while the request is in flight, so a double click cannot double-submit', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    const gate = deferred()
    const calls = installFetchStub([
      { url: DIRECTORY_PATH, method: 'GET', body: directoryPayload },
      { url: '/v1/auth/step-up', method: 'POST', body: { ok: true, valid_until: new Date(Date.now() + 5 * 60_000).toISOString() } },
      // The reset POST parks on the deferred gate so the busy window is
      // observable; the second confirm click lands inside it.
      { url: RESET_PATH, method: 'POST', body: () => gate.promise.then(() => ({ ok: true })) },
    ])
    const page = await mountAccounts(load)
    try {
      await waitFor(() => rowResetButton(page) != null, 'the staff directory row should render')
      await stepUp(page)
      await waitFor(() => !rowResetButton(page).disabled, 'the row Reset control should enable inside the window')
      await click(rowResetButton(page))
      await type(page.$('#staff-reset-pw'), 'A-Sufficient-Reset-Passw0rd!')
      await waitFor(() => !confirmResetButton(page)?.disabled, 'the confirm should enable with a valid password')

      // First confirm starts the request; the confirm must disable while pending.
      await click(confirmResetButton(page))
      assert.equal(confirmResetButton(page).disabled, true, 'the confirm is disabled while the reset is in flight')

      // A second click on the disabled control must not queue another POST.
      await click(confirmResetButton(page))

      gate.resolve()
      await waitFor(() => !page.text().includes('Reset password for reviewer.one'), 'the dialog closes after the single reset completes')
      assert.equal(calls.filter((c) => c.url === RESET_PATH).length, 1, 'exactly one password-reset POST left the browser')
      assert.ok(page.text().includes('Password reset for reviewer.one@staff.invalid'), 'the success notice renders for the reset account')
      assert.equal(page.$('[role="alert"]'), null, 'no error banner on the happy path')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearExposedAuthContext()
    await stop()
  }
})
