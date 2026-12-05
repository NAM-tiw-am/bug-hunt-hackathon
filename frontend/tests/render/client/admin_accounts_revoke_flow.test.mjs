// Client-render tier: the staff-session revoke flow on AdminAccounts (PR #88
// review fold, P3: the revoke confirmation gated on the step-up state
// captured when the dialog OPENED instead of the live window). Two paths:
//   - lapse: the admin steps up, opens the Revoke confirmation and leaves it
//     open past the five-minute window. The confirm must disable (the live
//     elevated state, re-read every render), an attempted click must stay
//     silent on the wire, and the dialog must say why it is disabled instead
//     of letting the request fail after the fact;
//   - busy: while the revoke POST is in flight the confirm is disabled, so a
//     second click cannot double-submit.
// The server keeps enforcing step-up independently; these pins hold the UI to
// its own promise that a disabled control never fires.

import { test } from 'node:test'
import { startHarness, exposedAuthContext, clearExposedAuthContext, authValue, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, click, submit, type, flush, act, React } from './setup.mjs'

const DIRECTORY_PATH = '/v1/admin/users?role=staff&limit=50&offset=0'
const REVOKE_PATH = '/v1/admin/sessions/s-1/revoke'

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
    // Sleep inside act: the page's 1 Hz step-up clock keeps ticking on real
    // timers while the test idles, and its state update lands in an act scope
    // instead of logging "not wrapped in act" noise.
    await act(async () => { await new Promise((r) => setTimeout(r, 5)) })
  }
  assert.fail(message)
}

const rowRevokeButton = (page) => page.$$('button').find((b) => b.textContent.trim() === 'Revoke')
const confirmRevokeButton = (page) => page.$$('button').find((b) => b.textContent.trim() === 'Revoke session')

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

test('revoke confirmation survives a step-up lapse mid-dialog: disabled, silent on the wire, dialog stays open', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    // The step-up response opens a ~2.5s window: enough to open the dialog
    // while elevated, then outlive it without slowing the suite down.
    const calls = installFetchStub([
      { url: DIRECTORY_PATH, method: 'GET', body: directoryPayload },
      { url: '/v1/auth/step-up', method: 'POST', body: { ok: true, valid_until: new Date(Date.now() + 2500).toISOString() } },
      { url: REVOKE_PATH, method: 'POST', body: { ok: true } },
    ])
    const page = await mountAccounts(load)
    try {
      await waitFor(() => rowRevokeButton(page) != null, 'the staff directory row should render')
      assert.equal(rowRevokeButton(page).disabled, true, 'before step-up the row Revoke control is gated')

      await stepUp(page)
      assert.equal(calls.filter((c) => c.url === '/v1/auth/step-up').length, 1, 'the panel POSTed the real step-up endpoint')

      await waitFor(() => !rowRevokeButton(page).disabled, 'the row Revoke control should enable inside the window')
      await click(rowRevokeButton(page))

      const confirm = confirmRevokeButton(page)
      assert.ok(confirm, 'the revoke confirmation dialog opened')
      assert.equal(confirm.disabled, false, 'the confirm is enabled while the window is live')

      // Let the page's 1 Hz step-up clock pass the window. The confirm must
      // disable on the LIVE elevated state, not the one captured at open.
      await waitFor(() => confirmRevokeButton(page)?.disabled, 'the confirm must disable once the window lapses', 10_000)
      assert.ok(
        page.text().toLowerCase().includes('identity confirmation lapsed'),
        'the dialog explains the lapse instead of disabling without a reason',
      )

      // An attempted confirm on the disabled control must not reach the wire,
      // and the component's own guard must hold even if a stale render lets a
      // click through: no POST, no error banner, dialog still open.
      await click(confirmRevokeButton(page))
      assert.equal(calls.filter((c) => c.url === REVOKE_PATH).length, 0, 'no revoke POST may leave after the window lapsed')
      assert.ok(page.text().includes('Revoke staff session'), 'the dialog stays open; the gate refused, not the server')
      assert.equal(page.$('[role="alert"]'), null, 'no error banner renders: the UI prevented the doomed request')
      assert.ok(!page.text().includes('Revoked the session'), 'no success notice may render')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearExposedAuthContext()
    await stop()
  }
})

test('revoke confirmation is disabled while the request is in flight, so a double click cannot double-submit', async () => {
  const { load, stop } = await startHarness({ exposeAuthContext: true })
  try {
    const gate = deferred()
    const calls = installFetchStub([
      { url: DIRECTORY_PATH, method: 'GET', body: directoryPayload },
      { url: '/v1/auth/step-up', method: 'POST', body: { ok: true, valid_until: new Date(Date.now() + 5 * 60_000).toISOString() } },
      // The revoke POST parks on the deferred gate so the busy window is
      // observable; the second confirm click lands inside it.
      { url: REVOKE_PATH, method: 'POST', body: () => gate.promise.then(() => ({ ok: true })) },
    ])
    const page = await mountAccounts(load)
    try {
      await waitFor(() => rowRevokeButton(page) != null, 'the staff directory row should render')
      await stepUp(page)
      await waitFor(() => !rowRevokeButton(page).disabled, 'the row Revoke control should enable inside the window')
      await click(rowRevokeButton(page))

      // First confirm starts the request; the confirm must disable while pending.
      await click(confirmRevokeButton(page))
      assert.equal(confirmRevokeButton(page).disabled, true, 'the confirm is disabled while the revoke is in flight')

      // A second click on the disabled control must not queue another POST.
      await click(confirmRevokeButton(page))

      gate.resolve()
      await waitFor(() => !page.text().includes('Revoke staff session'), 'the dialog closes after the single revoke completes')
      assert.equal(calls.filter((c) => c.url === REVOKE_PATH).length, 1, 'exactly one revoke POST left the browser')
      assert.ok(page.text().includes('Revoked the session of test device at'), 'the success notice renders for the revoked session')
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
