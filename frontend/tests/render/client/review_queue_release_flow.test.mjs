// Client-render tier: the review-queue release-with-reason flow (PDF-MAJ-5).
// The real Queue page mounts in a happy-dom document; its own useQuery
// fetches the queue through the stub at the HTTP seam, and the operator's
// clicks drive the component's real handlers: opening the release form on
// the claimer row, typing the reason into the controlled input, and
// submitting. The recorded wire log must show the POST /v1/review/items/{id}/release
// with the reason field, and the post-mutation refetch (the component's own
// invalidateQueries) must render the released row's new state — the stub
// answers the refetch with the mutated queue, exactly what the tier exists
// for (the SSR suites cannot do any of this: no events, prefetch is
// test-owned).

import { test } from 'node:test'
import { startHarness, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, click, type, flush, React } from './setup.mjs'

const REASON = 'Wrong category; the team resubmitted under the flag flow.'

/** Mutable queue state: the release mutation updates it, the refetch reads it. */
const queueState = {
  items: [
    {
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
      claimed_by_me: true,
    },
    {
      review_item_id: 'item-2',
      submission_id: 'sub-2',
      kind: 'bug_report',
      title: 'Unvalidated harbor webhook signature',
      file_path: 'src/harbor/webhook.py',
      line_range: [10, null],
      category: 'authentication_authorization',
      received_at: '2026-12-02T11:00:00Z',
      priority: 1,
      status: 'open',
      claimed_by_me: false,
    },
  ],
  next_cursor: null,
  total: 2,
}

/** Row for a review item, found by its rendered title. */
function rowFor(page, title) {
  return page.$$('[role="row"], tr').find((tr) => tr.textContent.includes(title))
}

test('Queue: release with a reason POSTs the release endpoint and the refetched row loses the claim', async () => {
  const { load, stop } = await startHarness()
  try {
    const Queue = (await load('/src/pages/review/Queue.tsx')).default
    const calls = installFetchStub([
      {
        url: /^\/v1\/review\/queue\?/,
        body: () => ({ items: queueState.items.map((i) => ({ ...i })), next_cursor: null, total: queueState.items.length }),
      },
      {
        // Stateful stub: the release mutation flips the item's server state,
        // so the component's own invalidateQueries refetch observes it.
        url: '/v1/review/items/item-1/release',
        method: 'POST',
        body: () => {
          const item = queueState.items.find((i) => i.review_item_id === 'item-1')
          item.status = 'open'
          item.claimed_by_me = false
          return { ok: true }
        },
      },
    ])
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(Queue), { queryClient: qc, path: '/review' })
    try {
      // The queue loads through the component's own queryFn (limit=20 page one).
      for (let i = 0; i < 50 && !page.text().includes('Crash on upload'); i++) await flush()
      assert.ok(page.text().includes('Crash on upload'), 'the queue rows render from the real query')

      // Exactly the live claim held by this reviewer offers Release.
      const releaseButtons = page.$$('[role="row"], tr').filter((tr) => [...tr.querySelectorAll('button')].some((b) => b.textContent === 'Release'))
      assert.equal(releaseButtons.length, 1, 'only the claimer row renders a Release control')
      assert.ok(page.text().includes('1 claimed by you'), 'the claimer count chip renders')

      // Open the release form on the claimer row.
      const row = rowFor(page, 'Crash on upload')
      await click([...row.querySelectorAll('button')].find((b) => b.textContent === 'Release'))
      const reasonInput = page.$('#release-reason-item-1')
      assert.ok(reasonInput, 'the release reason input renders for the opened form')

      // The confirm control stays disabled until the reason is long enough
      // (the component's own 3..500 gate).
      const confirm = page.$$('[role="row"], tr').flatMap((tr) => [...tr.querySelectorAll('button')]).find((b) => b.textContent === 'Confirm release')
      assert.ok(confirm && confirm.disabled, 'Confirm release is disabled for a too-short reason')

      await type(reasonInput, REASON)
      assert.ok(!confirm.disabled, 'Confirm release enables with a valid reason')

      await click(confirm)

      // The component's own release() built and sent the POST with the reason.
      const posts = calls.filter((c) => c.url === '/v1/review/items/item-1/release')
      assert.equal(posts.length, 1, 'exactly one release POST left the browser')
      assert.equal(posts[0].method, 'POST')
      assert.deepEqual(JSON.parse(posts[0].body), { reason: REASON })

      // The component invalidates the queue: the refetch returns the mutated
      // state and the row re-renders as an open, unclaimed item.
      for (let i = 0; i < 50 && !page.text().includes('2 open on this page'); i++) await flush()
      const releasedRow = rowFor(page, 'Crash on upload')
      assert.ok(releasedRow, 'the released row still renders')
      assert.ok([...releasedRow.querySelectorAll('button')].some((b) => b.textContent === 'Claim'), 'the released row now offers Claim')
      assert.ok(![...releasedRow.querySelectorAll('button')].some((b) => b.textContent === 'Release'), 'the released row no longer offers Release')
      assert.ok(page.text().includes('0 claimed by you'), 'the mine chip drops to zero after the release')
      assert.ok(page.text().includes('0 claimed on this page'), 'the claimed chip drops to zero after the release')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})

test('Queue: the queue query fetches the page-one URL the component really builds', async () => {
  // The SSR tier's known blind spot (PDF-MAJ-4), closed here for the queue:
  // the fetch the COMPONENT issues is on the wire log.
  const { load, stop } = await startHarness()
  try {
    const Queue = (await load('/src/pages/review/Queue.tsx')).default
    const calls = installFetchStub([
      { url: /^\/v1\/review\/queue\?/, body: () => ({ items: queueState.items.map((i) => ({ ...i })), next_cursor: null, total: queueState.items.length }) },
    ])
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(Queue), { queryClient: qc, path: '/review' })
    try {
      for (let i = 0; i < 50 && !page.text().includes('Crash on upload'); i++) await flush()
      const gets = calls.filter((c) => c.method === 'GET' && c.url.startsWith('/v1/review/queue'))
      assert.equal(gets.length, 1, 'exactly one queue GET fired')
      assert.equal(gets[0].url, '/v1/review/queue?limit=20', 'the component fetches page one WITH its client page size')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})
