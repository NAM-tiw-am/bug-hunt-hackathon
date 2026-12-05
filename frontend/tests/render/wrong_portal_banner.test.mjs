// Render tests for the wrong-portal handoff notice (PR #132 / review
// finding 4): when a participant signs in on the staff portal (or staff on
// the participant portal) the API answers 403 AUTH_WRONG_PORTAL with
// details.portal / details.portal_url, and the sign-in gate renders
// PortalHandoffNotice instead of the failure banner.
//
// SSR tier: the notice is a pure function of the ApiRequestError the gate
// hands it, so each case renders the REAL component with a controlled error
// object (built from the real ApiRequestError class, so the predicate's
// instanceof gate is exercised, not stubbed):
//   - a valid https portal_url renders the handoff link (href + visible
//     text) with rel="noopener noreferrer";
//   - a valid http portal_url is accepted too (the scheme allowlist is
//     http AND https);
//   - a javascript: portal_url and a non-URL string are refused by the
//     http(s) validation: no anchor, no leak of the raw value, and the
//     "Ask an organizer" fallback line renders instead;
//   - a missing or non-string portal_url degrades to the same fallback;
//   - a non-wrong-portal sign-in error is NOT the handoff: the predicate
//     rejects it and the normal ErrorBanner surface renders.
//
// The gate itself (which treatment a page picks) lives inside the two
// sign-in pages' submit handlers, which a server render never executes
// (no events in renderToString). Its decision is covered here at the unit
// the pages share: isWrongPortal() on the error shapes above and below,
// plus a source pin that both Login.tsx and AdminLogin.tsx route their
// error through the shared predicate -> notice -> ErrorBanner ternary.
// The interactive submit -> 403 -> banner flow is client-tier material
// (tests/render/client/), not this suite.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { startHarness, hasText, plainText, assert } from './harness.mjs'

const LOGIN_SRC = fileURLToPath(new URL('../../src/pages/Login.tsx', import.meta.url))
const ADMIN_LOGIN_SRC = fileURLToPath(new URL('../../src/pages/admin/AdminLogin.tsx', import.meta.url))

/** Anchor opening tags in a render (the notice emits at most one link). */
const anchors = (html) => html.match(/<a\b[^>]*>/g) ?? []

/** SSR render of the notice with a controlled error; it needs no providers. */
function noticeHtml(PortalHandoffNotice, error) {
  return renderToString(createElement(PortalHandoffNotice, { error }))
}

/**
 * Load the real gate units through the Vite SSR pipeline: the notice and
 * ErrorBanner treatments from src/ui/components.tsx plus the shared
 * isWrongPortal predicate, and the real ApiRequestError class from
 * src/lib/api.ts (the same module instance components.tsx imports, so
 * instanceof in the predicate matches the errors built here).
 */
async function loadGate() {
  const { load, stop } = await startHarness()
  try {
    const components = await load('/src/ui/components.tsx')
    const { ApiRequestError } = await load('/src/lib/api.ts')
    // The envelope api() normalizes a 403 AUTH_WRONG_PORTAL answer into.
    const wrongPortalError = (details) =>
      new ApiRequestError({
        code: 'AUTH_WRONG_PORTAL',
        serverMessage: 'This account signs in at the staff portal.',
        requestId: 'req-wrong-portal-0001',
        status: 403,
        details,
      })
    return {
      PortalHandoffNotice: components.PortalHandoffNotice,
      ErrorBanner: components.ErrorBanner,
      isWrongPortal: components.isWrongPortal,
      ApiRequestError,
      wrongPortalError,
      stop,
    }
  } catch (e) {
    await stop()
    throw e
  }
}

test('valid portal_url renders the handoff banner with a noopener link', async () => {
  const gate = await loadGate()
  try {
    const html = noticeHtml(gate.PortalHandoffNotice, gate.wrongPortalError({ portal: 'staff', portal_url: 'https://staff.example.com/signin' }))
    assert.ok(hasText(html, 'Wrong portal'), 'the banner title must render')
    assert.ok(html.includes('banner-tone-info'), 'the handoff is guidance (info tone), not a failure')
    assert.ok(html.includes('role="status"'), 'the notice announces as a status region')
    assert.ok(hasText(html, 'This account signs in at the staff portal.'), 'the server message renders verbatim')
    assert.ok(hasText(html, 'code: AUTH_WRONG_PORTAL'), 'the code line keeps the traceable error code')
    const links = anchors(html)
    assert.equal(links.length, 1, 'exactly one link renders for a valid portal_url')
    assert.ok(links[0].includes('href="https://staff.example.com/signin"'), 'the link targets the server-provided portal URL')
    assert.ok(links[0].includes('rel="noopener noreferrer"'), 'the handoff link must be noopener noreferrer')
    assert.ok(html.includes('>https://staff.example.com/signin</a>'), 'the visible link text is the portal URL itself')
    // The sentence composes ACROSS the anchor (text + element + text), which
    // hasText cannot bridge, so assert it on the separator-stripped render.
    assert.ok(
      /Continue at <a [^>]*href="https:\/\/staff\.example\.com\/signin"[^>]*>https:\/\/staff\.example\.com\/signin<\/a>\./.test(plainText(html)),
      'the handoff sentence composes as "Continue at <link>." around the portal anchor',
    )
    assert.ok(!html.includes('Ask an organizer'), 'no fallback line while a validated URL exists')
  } finally {
    await gate.stop()
  }
})

test('a valid http portal_url also becomes a link (the allowlist is http AND https)', async () => {
  const gate = await loadGate()
  try {
    // The AdminLogin mirror case: the server hands back the participant
    // portal, which may legitimately be plain http on an internal host.
    const html = noticeHtml(
      gate.PortalHandoffNotice,
      gate.wrongPortalError({ portal: 'participant', portal_url: 'http://portal.example.com/login' }),
    )
    const links = anchors(html)
    assert.equal(links.length, 1, 'an http portal_url is an absolute URL and must become a link')
    assert.ok(links[0].includes('href="http://portal.example.com/login"'), 'the link targets the http portal URL')
    assert.ok(links[0].includes('rel="noopener noreferrer"'), 'the http handoff link is noopener noreferrer too')
    assert.ok(
      /Continue at <a [^>]*href="http:\/\/portal\.example\.com\/login"[^>]*>http:\/\/portal\.example\.com\/login<\/a>\./.test(plainText(html)),
      'the handoff sentence composes as "Continue at <link>." around the http portal anchor',
    )
    assert.ok(!html.includes('Ask an organizer'), 'no fallback line while a validated URL exists')
  } finally {
    await gate.stop()
  }
})

test('a javascript: portal_url is refused: no anchor, organizer fallback renders', async () => {
  const gate = await loadGate()
  try {
    const html = noticeHtml(gate.PortalHandoffNotice, gate.wrongPortalError({ portal: 'staff', portal_url: 'javascript:alert(1)' }))
    assert.ok(hasText(html, 'Wrong portal'), 'the banner still renders (the credentials were valid)')
    assert.equal(anchors(html).length, 0, 'a javascript: portal_url must never become an anchor')
    assert.ok(!html.includes('javascript:alert(1)'), 'the rejected javascript: payload must not appear anywhere in the HTML')
    assert.ok(!html.includes('Continue at'), 'no handoff sentence without a validated URL')
    assert.ok(hasText(html, 'Ask an organizer for the address of the correct sign-in portal.'), 'the fallback guidance line renders')
  } finally {
    await gate.stop()
  }
})

test('an unparseable portal_url degrades the same way: no link, fallback line', async () => {
  const gate = await loadGate()
  try {
    const html = noticeHtml(gate.PortalHandoffNotice, gate.wrongPortalError({ portal: 'staff', portal_url: 'not a url' }))
    assert.ok(hasText(html, 'Wrong portal'), 'the banner still renders (the credentials were valid)')
    assert.equal(anchors(html).length, 0, 'a string that is not an absolute URL must not become an anchor')
    assert.ok(!html.includes('not a url'), 'the raw unparseable value must not leak into the rendered HTML')
    assert.ok(hasText(html, 'Ask an organizer for the address of the correct sign-in portal.'), 'the fallback guidance line renders')
  } finally {
    await gate.stop()
  }
})

test('a missing or non-string portal_url renders the organizer fallback, never a link', async () => {
  const gate = await loadGate()
  try {
    // Three server shapes that all reach the notice with no usable URL:
    // details without a portal_url key, a non-string portal_url value, and
    // details omitted entirely (the constructor defaults it to {}).
    const shapes = [{ portal: 'staff' }, { portal: 'staff', portal_url: 12345 }, {}]
    for (const details of shapes) {
      const html = noticeHtml(gate.PortalHandoffNotice, gate.wrongPortalError(details))
      assert.ok(hasText(html, 'Wrong portal'), `the banner renders for details ${JSON.stringify(details)}`)
      assert.equal(anchors(html).length, 0, `no anchor may render for details ${JSON.stringify(details)}`)
      assert.ok(
        hasText(html, 'Ask an organizer for the address of the correct sign-in portal.'),
        `the fallback guidance line renders for details ${JSON.stringify(details)}`,
      )
    }
  } finally {
    await gate.stop()
  }
})

test('isWrongPortal gates on the normalized ApiRequestError carrying AUTH_WRONG_PORTAL only', async () => {
  const gate = await loadGate()
  try {
    assert.equal(
      gate.isWrongPortal(gate.wrongPortalError({ portal: 'staff', portal_url: 'https://staff.example.com' })),
      true,
      'the 403 AUTH_WRONG_PORTAL envelope is the handoff case',
    )
    assert.equal(
      gate.isWrongPortal(new gate.ApiRequestError({ code: 'AUTH_INVALID_CREDENTIALS', serverMessage: 'Email or password is incorrect.', status: 401 })),
      false,
      'a regular sign-in failure is not a handoff',
    )
    assert.equal(
      gate.isWrongPortal(new gate.ApiRequestError({ code: 'AUTH_FORBIDDEN', serverMessage: 'This account does not have administrator access.', status: 403 })),
      false,
      'a same-status role failure is not a handoff either',
    )
    // The drift case the shared predicate exists for (review-audit round 1):
    // a non-ApiRequestError carrying the code must fall through to the
    // normal banner instead of half-rendering the notice.
    const impostor = new Error('carries the code but not the class')
    impostor.code = 'AUTH_WRONG_PORTAL'
    assert.equal(gate.isWrongPortal(impostor), false, 'a plain Error carrying the code is NOT the handoff')
    assert.equal(gate.isWrongPortal(null), false, 'no error is not a handoff')
    assert.equal(gate.isWrongPortal(undefined), false, 'an unset error is not a handoff')
  } finally {
    await gate.stop()
  }
})

test('a non-wrong-portal sign-in failure renders the normal error surface, never the handoff', async () => {
  const gate = await loadGate()
  try {
    const credentialsError = new gate.ApiRequestError({
      code: 'AUTH_INVALID_CREDENTIALS',
      serverMessage: 'Email or password is incorrect.',
      status: 401,
    })
    // The exact element both sign-in pages render in the gate's else branch.
    const html = renderToString(createElement(gate.ErrorBanner, { error: credentialsError, title: 'Sign in failed' }))
    assert.ok(hasText(html, 'Sign in failed'), 'the normal error surface keeps its title')
    assert.ok(hasText(html, 'Email or password is incorrect.'), 'the server message renders')
    assert.ok(hasText(html, 'code: AUTH_INVALID_CREDENTIALS'), 'the code line renders for support traces')
    assert.ok(html.includes('banner-tone-danger'), 'a real failure keeps the danger tone')
    assert.ok(!html.includes('Wrong portal'), 'the wrong-portal banner must not render for a regular failure')
    assert.ok(!html.includes('Continue at'), 'no handoff sentence')
    assert.ok(!html.includes('Ask an organizer'), 'no fallback guidance line')
    assert.equal(anchors(html).length, 0, 'no portal link')
  } finally {
    await gate.stop()
  }
})

test('both sign-in pages route their errors through the shared wrong-portal gate (source pin)', async () => {
  // The page-level gate lives in the submit handlers a server render never
  // runs, so pin the wiring the predicate feeds: each sign-in page must
  // decide the treatment through the SAME isWrongPortal ternary, render the
  // notice for the handoff, and keep ErrorBanner for everything else.
  const pages = [
    ['src/pages/Login.tsx', await readFile(LOGIN_SRC, 'utf8')],
    ['src/pages/admin/AdminLogin.tsx', await readFile(ADMIN_LOGIN_SRC, 'utf8')],
  ]
  for (const [page, src] of pages) {
    assert.ok(
      src.includes('isWrongPortal(error) ? ('),
      `${page}: the sign-in gate must branch on the shared isWrongPortal predicate`,
    )
    assert.ok(
      src.includes('<PortalHandoffNotice error={error} />'),
      `${page}: a wrong-portal error must render the handoff notice`,
    )
    assert.ok(
      src.includes('<ErrorBanner error={error}'),
      `${page}: every other error must keep the normal ErrorBanner surface`,
    )
  }
})
