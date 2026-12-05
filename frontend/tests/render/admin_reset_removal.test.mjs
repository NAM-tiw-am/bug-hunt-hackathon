// Render tests for AUD-001: the self-service admin password reset path was
// removed because its API contract (POST /v1/auth/password/reset) does not
// exist in the backend; the only real reset operation is the step-up-protected
// POST /v1/admin/users/{user_id}/password-reset performed by another admin.
// These tests pin the removal so no broken reset link can ship again:
//   1. the login page renders no reset link/URL and directs staff to another
//      authorized admin,
//   2. the staff router no longer resolves /admin/admins/reset (the old path
//      falls through to the catch-all 404 page instead of a reset form),
//   3. the shipped route table and login source contain no reset references.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, assert } from './harness.mjs'

// REM-002 split: admin routes live in the STAFF artifact (StaffApp.tsx); the
// public App entry is ParticipantApp.tsx and carries no admin surface.
const APP_SRC = fileURLToPath(new URL('../../src/StaffApp.tsx', import.meta.url))
const LOGIN_SRC = fileURLToPath(new URL('../../src/pages/admin/AdminLogin.tsx', import.meta.url))
const ACCOUNTS_SRC = fileURLToPath(new URL('../../src/pages/admin/AdminAccounts.tsx', import.meta.url))

test('AdminLogin directs forgotten passwords to another admin and ships no reset link', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const AdminLogin = (await load('/src/pages/admin/AdminLogin.tsx')).default
    // AuthProvider boots in the restoring-session state under renderToString
    // (effects never run), which is the anonymous state the login page serves.
    mockFetch([])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/admin/login'] },
          createElement(AuthProvider, null, createElement(AdminLogin)),
        ),
      ),
    )
    assert.ok(html.includes('Staff sign in'), 'the staff login heading renders')
    assert.ok(
      html.includes('Another authorized administrator must reset it for you'),
      'staff are directed to another admin for resets',
    )
    assert.ok(!html.includes('admins/reset'), 'no reset route may be referenced')
    assert.ok(!html.includes('complete reset'), 'the old reset link text must be gone')
    assert.ok(!/(href|to)=["'][^"']*reset/i.test(html), 'no link may target a reset path')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the removed /admin/admins/reset path renders the 404 fallback, not a reset form', async () => {
  const { load, stop } = await startHarness()
  try {
    const App = (await load('/src/StaffApp.tsx')).default
    mockFetch([])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(MemoryRouter, { initialEntries: ['/admin/admins/reset'] }, createElement(App)),
      ),
    )
    // Unknown admin paths fall through to the router's catch-all NotFound
    // route; the old dedicated reset route is gone, so no reset form may
    // render at that URL.
    assert.ok(html.includes('Page not found'), 'the old reset path must resolve to the 404 page')
    assert.ok(html.includes('404'), 'the 404 exhibit number renders')
    assert.ok(!html.includes('One-time token'), 'the reset form token field must not render')
    assert.ok(!html.includes('Set new password'), 'the reset form submit button must not render')
    assert.ok(!html.includes('admins/reset'), 'no reset URL may be emitted')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('the shipped route table and login source contain no reset references', async () => {
  const appSrc = await readFile(APP_SRC, 'utf8')
  const loginSrc = await readFile(LOGIN_SRC, 'utf8')
  // Round 3 (m10): regexes survive reformats (quote style, line breaks)
  // while keeping the removal contract exact. (REM-002 split: the staff
  // artifact's StaffApp.tsx is the file under test.)
  assert.ok(!/admins\/reset/.test(appSrc), 'StaffApp.tsx must not register a reset route')
  assert.ok(!/AdminPasswordReset/.test(appSrc), 'StaffApp.tsx must not import the removed reset page')
  assert.ok(!/AdminResetWrapper/.test(appSrc), 'StaffApp.tsx must not keep the removed route wrapper')
  assert.ok(!/admins\/reset/.test(loginSrc), 'AdminLogin.tsx must not link a reset route')
})

test('pins the admin console reset wiring: step-up-protected POST /v1/admin/users/{id}/password-reset (A-2)', async () => {
  const accountsSrc = await readFile(ACCOUNTS_SRC, 'utf8')
  // The login-page removal is pinned above; this pins the accounts console's
  // reset CTA wiring at the SOURCE level — the real admin operation
  // (POST /v1/admin/users/{user_id}/password-reset) must be called, not the
  // absent self-service route POST /v1/auth/password/reset-request, and the
  // flow must follow the shared step-up gate. A behavioral render pin
  // (mocked step-up + captured fetch) remains future work; the harness
  // now records request bodies, so it can be built on this foundation.
  assert.ok(
    !accountsSrc.includes('/v1/auth/password/reset-request'),
    'the absent self-service reset route must not be called',
  )
  assert.ok(
    accountsSrc.includes('/v1/admin/users/${') && accountsSrc.includes('password-reset'),
    'the reset must target POST /v1/admin/users/{user_id}/password-reset',
  )
  assert.ok(
    accountsSrc.includes('StepUpPanel') && accountsSrc.includes('needsStepUp'),
    'the reset flow must be gated on the shared step-up pattern',
  )
  assert.ok(
    !accountsSrc.includes('issuedToken'),
    'the backend returns { ok, email } and no token, so no token may be rendered',
  )
})
