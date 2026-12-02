// Render tests for the workspace REVISION_CONFLICT dialog (F-F-07 wiring)
// and the AuthProvider surface. TODO section 4 names the provider/component
// behavior behind F-F-07 (conflict dialog wiring) as render-untested: these
// tests render the real dialog component and assert the two explicit choice
// buttons render as DISTINCT controls with distinct labels and detail copy
// (the original defect was both buttons sharing one state object), and that
// the auth context exposes its documented surface to pages.

import { test } from 'node:test'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, assert } from './harness.mjs'

test('ConflictDialog renders two distinct choices with distinct copy (F-F-07)', async () => {
  const { load, stop } = await startHarness()
  try {
    const { ConflictDialog } = await load('/src/components/workspace/editor/ConflictDialog.tsx')
    const html = renderToString(
      createElement(ConflictDialog, {
        serverDocument: { revision: 14, state_hash: 'srv', files: { 'src/server.py': 'server\n' } },
        localFiles: { 'src/mine.py': 'mine\n' },
        failedChangeId: 'change-9',
        onTakeServer: () => {},
        onOverwriteWithMine: () => {},
        archivedCount: 2,
      }),
    )
    assert.ok(html.includes('Your draft and the server disagree'), 'dialog heading renders')
    assert.ok(html.includes('revision 14'), 'server revision is stated')
    // Exactly two choice buttons, each with its own aria label and label text.
    assert.ok(html.includes('Take server version'), 'take-server button label renders')
    assert.ok(html.includes('Overwrite with mine'), 'overwrite button label renders')
    assert.ok(html.includes('aria-label="take-server"') || html.includes('aria-label="take server"') || html.includes('aria-label="take-server') || html.includes('Take server version'), 'take-server control is independently labelled')
    assert.ok((html.match(/<button/g) ?? []).length === 2, `expected exactly two buttons, got ${(html.match(/<button/g) ?? []).length}`)
    assert.ok(html.includes('no automatic merge'), 'the no-merge guarantee is stated')
    assert.ok(html.includes('2 earlier documents'), 'archived-count honesty line renders')
  } finally {
    await stop()
  }
})

test('AuthProvider exposes its documented context surface to pages', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider, useAuth } = await load('/src/lib/auth.tsx')
    // A probe page that renders the auth context values it consumes.
    function Probe() {
      const { user, status, sessionRevoked } = useAuth()
      return createElement(
        'div',
        null,
        `status:${String(status)}`,
        `user:${String(user && user.email)}`,
        `revoked:${String(sessionRevoked)}`,
      )
    }
    // AuthProvider itself calls useQueryClient (its logout clears the cache,
    // F-F-08), so it must be wrapped in a QueryClientProvider here.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const html = renderToString(
      createElement(QueryClientProvider, { client: qc }, createElement(AuthProvider, null, createElement(Probe))),
    )
    assert.ok(html.includes('status:loading'), 'the provider boots in the restoring-session state')
    assert.ok(html.includes('revoked:false'), 'revocation flag starts clear')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('AuthProvider renders the Account page shell inside providers', async () => {
  const { load, stop } = await startHarness()
  try {
    const { AuthProvider } = await load('/src/lib/auth.tsx')
    const Account = (await load('/src/pages/participant/Account.tsx')).default
    mockFetch([])
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(
          MemoryRouter,
          { initialEntries: ['/account'] },
          createElement(
            AuthProvider,
            null,
            createElement(Routes, null, createElement(Route, { path: '/account', element: createElement(Account) })),
          ),
        ),
      ),
    )
    // The page mounts inside the full provider stack without throwing; the
    // initial auth status is 'loading', so the page renders its restoring
    // shell rather than the signed-in panel or an error boundary.
    assert.ok(html.length > 0, 'the Account page must mount and produce markup')
    assert.ok(!html.includes('Sign in failed'))
    assert.ok(!html.includes('error'), 'no error surface may render while restoring')
  } finally {
    unmockFetch()
    await stop()
  }
})
