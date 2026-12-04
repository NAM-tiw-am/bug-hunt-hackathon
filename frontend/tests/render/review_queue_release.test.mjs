// Render tests for the reviewer claim-release control (spec 6.7 / wave 2):
// the Release action must exist ONLY for the live claim the signed-in
// reviewer holds (claimed_by_me with status 'claimed') on both the queue row
// and the review detail decision desk. Open items and claims held by other
// reviewers must not see it; the server still re-checks ownership on the
// POST /v1/review/items/{id}/release call. The same claimed_by_me gate drives
// the decision desk (PDF-MIN-20): a claim held elsewhere renders the muted
// "Claimed by another reviewer" state instead of the decision form, and every
// queue page fetch carries the client page size (PDF-MIN-14).
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literals and request-URL
// fragments read from the page source) so key/URL drift fails this suite
// (PDF-MAJ-4). Real fetching and event-driven flows are covered by the
// client tier in tests/render/client/.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { startHarness, mockFetch, unmockFetch, renderWithQueries, hasText, plainText, assertQueryContract, assert } from './harness.mjs'

const QUEUE_SRC = fileURLToPath(new URL('../../src/pages/review/Queue.tsx', import.meta.url))
const ITEM_SRC = fileURLToPath(new URL('../../src/pages/review/ItemDetail.tsx', import.meta.url))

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

/** Review detail fixture (GET /v1/review/items/{id}): the payload carries
 * only the server-computed claimed_by_me flag, never a claimed_by field. */
function detail(over = {}) {
  return {
    review_item_id: 'item-1',
    status: 'claimed',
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
 * Render the review detail page at /review/items/item-1 with the app's own
 * api module (the page reads claim ownership only from the server-computed
 * claimed_by_me flag, so no auth provider is needed) and the item query
 * prefetched through the same api module.
 */
async function renderDetail(load) {
  const { api } = await load('/src/lib/api.ts')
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
        createElement(Routes, null, createElement(Route, { path: '/review/items/:itemId', element: createElement(ReviewItem) })),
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
        // The component's own queryFn builds /v1/review/queue?limit=20 for
        // page one (queuePageUrl), so the route matches that real shape.
        match: /^\/v1\/review\/queue\?limit=20$/,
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
      queries: [{ key: ['review-queue', null], path: '/v1/review/queue?limit=20' }],
      routerPath: '/review',
    })
    assert.equal(releaseButtons(html), 1, 'exactly the live-claim row renders a Release control')
    assert.ok(html.includes('>Release</button>'), 'the claimer row offers the Release action')
    assert.ok(html.includes('yours'), 'the claimer row is tagged as the reviewer own claim')
    assert.ok(html.includes('>Claim</button>'), 'the open rows keep the Claim action')
    assert.ok(html.includes('>Open</a>'), 'claimed rows keep the Open link')
    assert.equal(calls.length, 1, 'only the prefetched queue GET was issued')
    assert.equal(calls[0].path, '/v1/review/queue?limit=20', 'the fixture matches the component-built page-one URL')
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
        match: /^\/v1\/review\/queue\?limit=20$/,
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
      queries: [{ key: ['review-queue', null], path: '/v1/review/queue?limit=20' }],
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

test('Review item detail hides the decision desk and names the claim holder for claims held elsewhere', async () => {
  // PDF-MIN-20: a claimed item whose claimed_by_me flag is false must not
  // render the decision form (the former status-only gate enabled it and the
  // reviewer only met the server refusal at submit time); the muted
  // "Claimed by another reviewer" state renders instead.
  const { load, stop } = await startHarness()
  try {
    mockFetch([{ match: '/v1/review/items/item-1', body: detail({ claimed_by_me: false }) }])
    const html = await renderDetail(load)
    assert.ok(!html.includes('rv-release-reason'), 'the release reason input must not render')
    assert.ok(!html.includes('Release claim'), 'the release submit button must not render')
    assert.ok(!html.includes('Release this claim'), 'the release section must not render')
    assert.ok(!html.includes('yours'), 'the header must not tag another reviewer claim as the reviewer own')
    assert.ok(!html.includes('Record decision'), 'the decision form must not render for a claim held elsewhere')
    assert.ok(!html.includes('rv-decision'), 'the decision select must not render for a claim held elsewhere')
    assert.ok(html.includes('Claimed by another reviewer'), 'the muted held-elsewhere state renders instead')
  } finally {
    unmockFetch()
    await stop()
  }
})

test('Review item detail hides the release form when the item is not actively claimed', async () => {
  // review cycle 1: the status half of the gate must discriminate on the
  // detail surface too - claimed_by_me without a live 'claimed' status (open
  // or decided item) must not offer the release control.
  const { load, stop } = await startHarness()
  try {
    mockFetch([
      { match: '/v1/review/items/item-1', body: detail({ status: 'open', claimed_by_me: true }) },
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

test('Queue page fetches always carry the client page size', async () => {
  // PDF-MIN-14: the endpoint's server default is 50 rows, so the first page
  // fetch must send limit=PAGE_SIZE exactly like every cursor page; otherwise
  // page 1 answers 50 rows and rows 21-50 come back again as "page 2".
  const { load, stop } = await startHarness()
  try {
    const { queuePageUrl } = await load('/src/pages/review/Queue.tsx')
    assert.equal(queuePageUrl(null), '/v1/review/queue?limit=20', 'the first page sends limit=20 like every cursor page')
    assert.equal(queuePageUrl('aGVsbG8'), '/v1/review/queue?cursor=aGVsbG8&limit=20', 'cursor pages keep the cursor and the limit')
  } finally {
    await stop()
  }
})

test("query contract: the prefetched keys and URLs appear in the pages' real queryFns (PDF-MAJ-4)", async () => {
  // The SSR prefetch is test-owned, so drift in the component would render
  // green from the prefetched cache. The fixtures above were aligned to the
  // component (page one carries ?limit=20 exactly like queuePageUrl builds);
  // this pin reads the real source so future key/URL drift fails here.
  const queueSrc = await readFile(QUEUE_SRC, 'utf8')
  assertQueryContract(
    queueSrc,
    [
      { key: "['review-queue', cursor]", url: 'queuePageUrl(cursor)' },
      { key: 'limit=${PAGE_SIZE}' },
    ],
    'src/pages/review/Queue.tsx',
  )
  const itemSrc = await readFile(ITEM_SRC, 'utf8')
  assertQueryContract(
    itemSrc,
    [
      { key: "['review-item', itemId]", url: '/v1/review/items/${itemId}' },
    ],
    'src/pages/review/ItemDetail.tsx',
  )
})

test('Queue renders the error envelope banner (role=alert) when the queue fetch fails with 500', async () => {
  // PDF-MIN-29: the reviewer queue's failure path — the server 500 envelope
  // must surface through the page's ErrorBanner (role="alert") with the
  // server's code and message, not crash or render rows. role="alert" exists
  // on ErrorBanner in src/ui/components.tsx (verified, not assumed).
  const { load, stop } = await startHarness()
  const savedFetch = globalThis.fetch
  try {
    const Queue = (await load('/src/pages/review/Queue.tsx')).default
    const { api } = await load('/src/lib/api.ts')
    globalThis.fetch = async () => ({
      ok: false,
      status: 500,
      headers: new Map(),
      json: async () => ({
        error: { code: 'REVIEW_QUEUE_DOWN', message: 'The queue is temporarily unavailable.', request_id: 'req-q-500', details: {} },
      }),
    })
    const qc = new QueryClient({
      // retryOnMount: false keeps the observer from flipping the cached error
      // back to pending during the render.
      defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity, retryOnMount: false } },
    })
    await qc.fetchQuery({ queryKey: ['review-queue', null], queryFn: () => api('/v1/review/queue?limit=20') }).catch(() => undefined)
    const html = renderToString(
      createElement(
        QueryClientProvider,
        { client: qc },
        createElement(MemoryRouter, { initialEntries: ['/review'] }, createElement(Routes, null, createElement(Route, { path: '/review', element: createElement(Queue) }))),
      ),
    )
    const text = plainText(html)
    assert.ok(html.includes('role="alert"'), 'the error banner renders with role="alert"')
    assert.ok(text.includes('The queue is temporarily unavailable.'), 'the server message surfaces verbatim')
    assert.ok(text.includes('code: REVIEW_QUEUE_DOWN'), 'the server error code surfaces')
    assert.ok(!text.includes('Crash on upload'), 'no queue rows render on a failed load')
    assert.ok(html.includes('>Retry</button>'), 'the retry control renders')
  } finally {
    globalThis.fetch = savedFetch
    await stop()
  }
})

test('Queue renders its empty state when the server answers no items (no crash)', async () => {
  // PDF-MIN-29: the reviewer queue's empty path — an empty first page must
  // render the page's empty state and keep the chips truthful.
  const { load, stop } = await startHarness()
  try {
    const Queue = (await load('/src/pages/review/Queue.tsx')).default
    mockFetch([{ match: /^\/v1\/review\/queue\?limit=20$/, body: { items: [], next_cursor: null, total: 0 } }])
    const { html } = await renderWithQueries({
      load,
      element: createElement(Queue),
      queries: [{ key: ['review-queue', null], path: '/v1/review/queue?limit=20' }],
      routerPath: '/review',
    })
    const text = plainText(html)
    assert.ok(text.includes('Queue is empty'), 'the empty state renders')
    assert.ok(hasText(text, '0 in queue'), 'the total chip counts zero')
    assert.ok(!text.includes('>Claim</button>') && !text.includes('>Release</button>'), 'no row controls render without rows')
    assert.ok(!text.includes('Loading queue'), 'loading is over')
  } finally {
    unmockFetch()
    await stop()
  }
})
