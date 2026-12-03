// Render tests for the reviewer claim-release control (spec 6.7 / wave 2):
// the Release action must exist ONLY for the live claim the signed-in
// reviewer holds (claimed_by_me with status 'claimed') on both the queue row
// and the review detail decision desk. Open items and claims held by other
// reviewers must not see it; the server still re-checks ownership on the
// POST /v1/review/items/{id}/release call.

import { test } from 'node:test'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, assert } from './harness.mjs'

/** Queue row fixture (GET /v1/review/queue item). */
function queueItem(over = {}) {
  return {
    review_item_id: 'item-1',
    submission_id: 'sub-1',
    kind: 'bug_report',
    title: 'Crash on upload',
    file_path: 'src/app.py',
    line_range: [10, 20],
    category: 'logic',
    received_at: '2026-12-02T10:00:00Z',
    priority: 0,
    status: 'claimed',
    claimed_by_me: false,
    ...over,
  }
}

/** Review detail fixture (GET /v1/review/items/{id}). */
function detail(over = {}) {
  return {
    review_item_id: 'item-1',
    status: 'claimed',
    claimed_by: 'rev-1',
    claimed_by_me: true,
    submission: {
      id: 'sub-1',
      kind: 'bug_report',
      title: 'Crash on upload',
      payload: { summary: 'Uploads crash the worker', cause: 'unbounded read' },
      file_path: 'src/app.py',
      line_start: 10,
      line_end: 20,
      category: 'logic',
      received_at: '2026-12-02T10:00:00Z',
      receipt_code: 'RC-TTST-01',
      flag_code: null,
      status: 'in_review',
    },
    file: { content: 'def run():\n    pass\n', lang: 'python', line_count: 2 },
    team_total_reports: 3,
    ...over,
  }
}

/** Number of Release buttons the queue table rendered. */
function releaseButtons(html) {
  return (html.match(/>Release<\/button>/g) ?? []).length
}

/**
 * Render the review detail page at /review/items/item-1 with the AuthProvider
 * stack (the page reads the signed-in reviewer for the claimed_by fallback)
 * and the item query prefetched through the app's own api module.
 */
async function renderDetail(load) {
  const { api } = await load('/src/lib/api.ts')
  const { AuthProvider } = await load('/src/lib/auth.tsx')
  const ReviewItem = (await load('/src/pages/review/ItemDetail.tsx')).default
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity } } })
  await qc.prefetchQuery({ queryKey: ['review-item', 'item-1'], queryFn: () => api('/v1/review/items/item-1') })
  const html = renderToString(
    createElement(
      QueryClientProvider,
      { client: qc },
      createElement(
        MemoryRouter,
        { initialEntries: ['/review/items/item-1'] },
        createElement(
          AuthProvider,
          null,
          createElement(Routes, null, createElement(Route, { path: '/review/items/:itemId', element: createElement(ReviewItem) })),
        ),
      ),
    ),
  )
  return html
}

test('Queue renders the Release control only on the claimer row', async () => {
  const { load, stop } = await startHarness()
  try {
    const Queue = (await load('/src/pages/review/Queue.tsx')).default
    const calls = mockFetch([
      {
        match: '/v1/review/queue',
        body: {
          items: [
            queueItem({ review_item_id: 'item-1', claimed_by_me: true }),
            queueItem({ review_item_id: 'item-2', claimed_by_me: false }),
            queueItem({ review_item_id: 'item-3', status: 'open', claimed_by_me: false }),
            // review cycle 1: the status half of the gate must discriminate on
            // its own - claimed_by_me WITHOUT a live 'claimed' status must not
            // render the Release control (stale flag / draft state).
            queueItem({ review_item_id: 'item-4', status: 'open', claimed_by_me: true }),
          ],
          next_cursor: null,
          total: 4,
        },
      },
    ])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Queue),
      queries: [{ key: ['review-queue', null], path: '/v1/review/queue' }],
      routerPath: '/review',
    })
    assert.equal(releaseButtons(html), 1, 'exactly the live-claim row renders a Release control')
    assert.ok(html.includes('>Release</button>'), 'the claimer row offers the Release action')
    assert.ok(html.includes('yours'), 'the claimer row is tagged as the reviewer own claim')
    assert.ok(html.includes('>Claim</button>'), 'the open rows keep the Claim action')
    assert.ok(html.includes('>Open</a>'), 'claimed rows keep the Open link')
    assert.equal(calls.length, 1, 'only the prefetched queue GET was issued')
    assert.equal(calls[0].path, '/v1/review/queue')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Queue renders no Release control when no live claim belongs to the reviewer', async () => {
  const { load, stop } = await startHarness()
  try {
    const Queue = (await load('/src/pages/review/Queue.tsx')).default
    mockFetch([
      {
        match: '/v1/review/queue',
        body: {
          items: [
            queueItem({ review_item_id: 'item-2', claimed_by_me: false }),
            queueItem({ review_item_id: 'item-3', status: 'open', claimed_by_me: false }),
          ],
          next_cursor: null,
          total: 2,
        },
      },
    ])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Queue),
      queries: [{ key: ['review-queue', null], path: '/v1/review/queue' }],
      routerPath: '/review',
    })
    assert.equal(releaseButtons(html), 0, 'no row may render a Release control')
    assert.ok(!html.includes('release-reason-'), 'no release reason input id may render')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Review item detail renders the release form for the claimer', async () => {
  const { load, stop } = await startHarness()
  try {
    const calls = mockFetch([{ match: '/v1/review/items/item-1', body: detail() }])
    const html = await renderDetail(load)
    assert.ok(html.includes('Release this claim'), 'the release section renders for the claimer')
    assert.ok(html.includes('rv-release-reason'), 'the release reason input renders')
    assert.ok(html.includes('Release claim'), 'the release submit button renders')
    assert.ok(html.includes('yours'), 'the header tags the reviewer as the claimer')
    assert.ok(html.includes('Record decision'), 'the decision desk still renders for a claimed item')
    assert.equal(calls.length, 1, 'only the prefetched detail GET was issued')
    assert.equal(calls[0].path, '/v1/review/items/item-1')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Review item detail hides the release form from other reviewers', async () => {
  const { load, stop } = await startHarness()
  try {
    mockFetch([{ match: '/v1/review/items/item-1', body: detail({ claimed_by: 'rev-2', claimed_by_me: false }) }])
    const html = await renderDetail(load)
    assert.ok(!html.includes('rv-release-reason'), 'the release reason input must not render')
    assert.ok(!html.includes('Release claim'), 'the release submit button must not render')
    assert.ok(!html.includes('Release this claim'), 'the release section must not render')
    assert.ok(!html.includes('yours'), 'the header must not tag another reviewer claim as the reviewer own')
    assert.ok(html.includes('Record decision'), 'the decision desk still renders for a claimed item')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Review item detail hides the release form when the item is not actively claimed', async () => {
  // review cycle 1: the status half of the gate must discriminate on the
  // detail surface too - claimed_by_me/claimed_by without a live 'claimed'
  // status (open or decided item) must not offer the release control.
  const { load, stop } = await startHarness()
  try {
    mockFetch([
      { match: '/v1/review/items/item-1', body: detail({ status: 'open', claimed_by: 'rev-1', claimed_by_me: true }) },
    ])
    const html = await renderDetail(load)
    assert.ok(!html.includes('rv-release-reason'), 'the release reason input must not render for an open item')
    assert.ok(!html.includes('Release claim'), 'the release submit button must not render for an open item')
    assert.ok(!html.includes('Release this claim'), 'the release section must not render for an open item')
  } finally {
    unmockFetch()
    await stop()
  }
})
