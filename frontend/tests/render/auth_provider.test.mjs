// Render tests for AuthProvider behavior (TODO section 4 / AUD-042): the
// provider behind the workspace/auth findings. Under renderToString the
// provider's restore effect never runs (a server render executes no
// effects), so the states observable through the REAL provider are:
//   - the boot state: status 'loading' (session restore in flight), the
//     revocation flag clear, and the full documented context surface;
//   - the real wiring of the login/logout callbacks a page invokes: login
//     drives POST /v1/auth/login then GET /v1/me and stores the access token
//     in memory only; logout drives POST /v1/auth/logout and clears every
//     cached query (F-F-08, the stale-account-data fix);
//   - homePathFor: the console target each role is sent to (the decision the
//     guard's deny panel and the public topbar link use).
// The authed/anon guard BRANCHES those states feed are covered by
// admin_route_guard.test.mjs (the real AuthContext with controlled values);
// the provider's own effect transitions are covered by the lib-level suites.

import { test } from 'node:test'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { startHarness, mockFetch, unmockFetch, assert } from './harness.mjs'

const LOGIN_RESPONSE = {
  access_token: 'tok-journey-1234567890',
  expires_at: '2026-12-02T12:00:00Z',
  server_time: '2026-12-02T10:00:00Z',
  user: { id: '44444444-4444-4444-8444-444444444444', email: 'p1.team1@example.com', name: 'Asha', role: 'participant' },
}

const ME = {
  id: '44444444-4444-4444-8444-444444444444',
  email: 'p1.team1@example.com',
  name: 'Asha',
  role: 'participant',
  team: { id: '22222222-2222-4222-8222-222222222222', name: 'Team Lambda', join_code: 'JOIN-1' },
  rules_accepted: true,
  rules_version: 1,
}

/**
 * Render AuthProvider with a probe that captures the live context value the
 * provider memoized, so the test can drive the provider's own callbacks.
 * AuthProvider calls useQueryClient (logout clears the cache), so the probe
 * tree must sit inside a QueryClientProvider.
 */
async function renderWithProbe(load) {
  const { AuthProvider, useAuth } = await load('/src/lib/auth.tsx')
  let captured = null
  function Probe() {
    captured = useAuth()
    return createElement('div', null, 'PROBE')
  }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  const html = renderToString(
    createElement(QueryClientProvider, { client: qc }, createElement(AuthProvider, null, createElement(Probe))),
  )
  return { html, captured, qc }
}

test('AuthProvider boots in the restoring state and exposes its documented surface', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch([])
    const { html, captured } = await renderWithProbe(load)
    assert.ok(html.includes('PROBE'), 'the provider renders its children')
    assert.ok(captured, 'the context value is captured through the real provider')
    assert.equal(captured.status, 'loading', 'the provider boots restoring the session (effects run client-side)')
    assert.equal(captured.user, null, 'no user is exposed before the session restores')
    assert.equal(captured.sessionRevoked, false, 'the revocation flag starts clear')
    // The full documented AuthContextValue surface must be present so pages
    // (Account, Login, chrome) can rely on it.
    for (const fn of ['login', 'logout', 'refreshMe', 'acceptRules']) {
      assert.equal(typeof captured[fn], 'function', `the provider exposes ${fn}()`)
    }
  } finally {
    unmockFetch()
    await stop()
  }
})

test('login wires POST /v1/auth/login + GET /v1/me and keeps the token in memory', async () => {
  const { load, stop } = await startHarness()
  const apiMod = await load('/src/lib/api.ts')
  apiMod.setAccessToken(null)
  try {
    const calls = mockFetch([
      { match: '/v1/auth/login', body: LOGIN_RESPONSE },
      { match: '/v1/me', body: ME },
    ])
    const { captured } = await renderWithProbe(load)
    const res = await captured.login('p1.team1@example.com', 'Dev-only!Passw0rd!')
    // Real wiring: the login POST goes out first with the credentials body.
    assert.equal(calls.length, 2, 'login performs exactly the two documented requests')
    assert.equal(calls[0].path, '/v1/auth/login')
    assert.equal(calls[0].method, 'POST')
    assert.equal(calls[1].path, '/v1/me', 'login hydrates the user from /v1/me')
    assert.equal(calls[1].method, 'GET')
    // The response contract is returned to the caller (LoginResponse).
    assert.equal(res.access_token, LOGIN_RESPONSE.access_token)
    // The access token lives in the api module's memory slot only.
    assert.equal(apiMod.getAccessToken(), LOGIN_RESPONSE.access_token, 'the access token is stored in memory')
  } finally {
    apiMod.setAccessToken(null)
    unmockFetch()
    await stop()
  }
})

test('logout signs out through POST /v1/auth/logout and drops every cached query (F-F-08)', async () => {
  const { load, stop } = await startHarness()
  const apiMod = await load('/src/lib/api.ts')
  apiMod.setAccessToken('tok-before-logout')
  try {
    const calls = mockFetch([{ match: '/v1/auth/logout', body: { ok: true } }])
    const { captured, qc } = await renderWithProbe(load)
    // F-F-08: logout must clear the whole query cache so the next account
    // cannot see the previous account's cached data. The provider calls the
    // QueryClient it read via useQueryClient; observe that exact instance.
    const cleared = []
    const originalClear = qc.clear.bind(qc)
    qc.clear = () => {
      cleared.push(true)
      originalClear()
    }
    await captured.logout()
    assert.equal(calls.length, 1, 'logout performs exactly the logout POST')
    assert.equal(calls[0].path, '/v1/auth/logout')
    assert.equal(calls[0].method, 'POST')
    assert.equal(cleared.length, 1, 'the provider clears the query cache it consumed (F-F-08)')
    assert.equal(apiMod.getAccessToken(), null, 'the in-memory access token is dropped')
  } finally {
    apiMod.setAccessToken(null)
    unmockFetch()
    await stop()
  }
})

test('homePathFor routes each role to its own console', async () => {
  const { load, stop } = await startHarness()
  try {
    // PR final R3 (reviewer 4 F-7): the SHARED homePathFor is the
    // participant-surface contract — staff console paths live ONLY in the
    // staff-only import graph (src/staff/paths.ts) so they never ship in the
    // public participant artifact (banned by the CI bundle scan).
    const { homePathFor } = await load('/src/lib/auth.tsx')
    assert.equal(homePathFor('reviewer'), '/', 'staff roles on the public origin get the landing page (their consoles live on the admin origin)')
    assert.equal(homePathFor('organizer'), '/', 'staff roles on the public origin get the landing page (their consoles live on the admin origin)')
    assert.equal(homePathFor('admin'), '/', 'staff roles on the public origin get the landing page (their consoles live on the admin origin)')
    // Participants land on the arena prototype ONLY in demo builds
    // (VITE_ARENA_DEMO fails closed); every other build sends them to the
    // server-driven dashboard. Both targets are the module's documented
    // contract; the harness server runs a dev build, so either is correct.
    assert.ok(
      ['/dashboard', '/arena/overview'].includes(homePathFor('participant')),
      'participants land on the dashboard or the demo arena, never a staff console',
    )
    // The staff-only entry keeps the per-role console targets.
    const { staffHomePathFor } = await load('/src/staff/paths.ts')
    assert.equal(staffHomePathFor('reviewer'), '/review', 'reviewers land on the review queue (staff artifact)')
    assert.equal(staffHomePathFor('organizer'), '/admin', 'organizers land on the admin console (staff artifact)')
    assert.equal(staffHomePathFor('admin'), '/admin', 'admins land on the admin console (staff artifact)')
  } finally {
    await stop()
  }
})

test('login sends the tenant slug only when non-blank, trimmed (PR #72 tenant login contract)', async () => {
  const { load, stop } = await startHarness()
  const apiMod = await load('/src/lib/api.ts')
  apiMod.setAccessToken(null)
  try {
    const calls = mockFetch([
      { match: '/v1/auth/login', body: LOGIN_RESPONSE },
      { match: '/v1/me', body: ME },
    ])
    const { captured } = await renderWithProbe(load)

    // blank/whitespace organization: the key is OMITTED - the request body is
    // byte-identical to the pre-tenant login (the DEPLOYMENT_RUNBOOK claim).
    await captured.login('p1.team1@example.com', 'Dev-only!Passw0rd!', '   ')
    // path-filtered, not index-based: the login under test is the /v1/auth/login
    // call itself, wherever the provider's boot requests land in `calls`.
    let sent = JSON.parse(calls.filter((c) => c.path === '/v1/auth/login')[0].body)
    assert.deepEqual(Object.keys(sent).sort(), ['email', 'password'], 'a blank organization must not send a tenant key')
    assert.equal(sent.email, 'p1.team1@example.com')

    // a filled organization is sent TRIMMED, alongside the credentials.
    await captured.login('p1.team1@example.com', 'Dev-only!Passw0rd!', '  sdc-vitb  ')
    sent = JSON.parse(calls.filter((c) => c.path === '/v1/auth/login')[1].body)
    assert.deepEqual(
      Object.keys(sent).sort(),
      ['email', 'password', 'tenant'],
      'a non-blank organization sends the tenant slug'
    )
    assert.equal(sent.tenant, 'sdc-vitb', 'the slug is trimmed before sending')
    assert.equal(sent.email, 'p1.team1@example.com')
  } finally {
    apiMod.setAccessToken(null)
    unmockFetch()
    await stop()
  }
})
