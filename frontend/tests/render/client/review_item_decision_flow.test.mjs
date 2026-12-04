// Client-render tier: the review-item decision flow (PDF-MAJ-5). The real
// ItemDetail page mounts at /review/items/:itemId in a happy-dom document;
// its own useQuery loads the detail through the stub, and the claim holder
// records a decision through the page's real handlers: selecting a decision,
// moving a rubric slider, typing notes, and submitting the decision form.
// The recorded wire log must show the POST /v1/review/items/{id}/decision
// with the documented body, and the component's own success branch must
// replace the desk with the "Decision recorded" banner. (The SSR tier can
// only pin the markup: no event ever fired there.)

import { test } from 'node:test'
import { startHarness, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, click, submit, type, flush, React } from './setup.mjs'

function detail() {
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
  }
}

test('ItemDetail: the claim holder records a decision and the POST carries the rubric and notes', async () => {
  const { load, stop } = await startHarness()
  try {
    const ReviewItem = (await load('/src/pages/review/ItemDetail.tsx')).default
    const calls = installFetchStub([
      { url: '/v1/review/items/item-1', body: detail() },
      { url: '/v1/review/items/item-1/decision', method: 'POST', body: { ok: true, decision: 'accept_full' } },
    ])
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(ReviewItem), {
      queryClient: qc,
      path: '/review/items/item-1',
      route: '/review/items/:itemId',
    })
    try {
      // The detail loads through the component's own queryFn and the claim
      // holder sees the full decision desk.
      for (let i = 0; i < 50 && page.$('#rv-decision') === null; i++) await flush()
      assert.ok(page.$('#rv-decision'), 'the decision select renders for the claim holder')
      assert.ok(page.text().includes('yours'), 'the header tags the claim as the reviewer own')
      assert.ok(page.text().includes('Release this claim'), 'the release section renders for the claimer')

      // Drive the real handlers: select a decision, move one rubric slider,
      // type notes. The slider value is one the step grid accepts in
      // happy-dom's range validation (0.1 = 2 x 0.05; a float-modulo quirk
      // marks some grid-aligned values like 0.5 stepMismatch-invalid, which
      // would block the button-click submission through constraint
      // validation).
      await type(page.$('#rv-decision'), 'accept_full')
      await type(page.$('#rv-functionality'), '0.1')
      await type(page.$('#rv-notes'), 'Verified the unbounded read in the upload handler.')

      const submitButton = page.$$('[type="submit"], button').find((b) => b.textContent === 'Record decision')
      assert.ok(submitButton && !submitButton.disabled, 'Record decision enables once a decision is selected')
      await click(submitButton)

      // The page's own submitDecision built the documented body.
      const posts = calls.filter((c) => c.url === '/v1/review/items/item-1/decision')
      assert.equal(posts.length, 1, 'exactly one decision POST left the browser')
      assert.equal(posts[0].method, 'POST')
      assert.deepEqual(JSON.parse(posts[0].body), {
        decision: 'accept_full',
        rubric: { functionality: 0.1, root_cause: 0, code_quality: 0, testing: 0, evidence: 0 },
        notes: 'Verified the unbounded read in the upload handler.',
      })

      // The success branch replaces the desk with the recorded banner.
      for (let i = 0; i < 50 && !page.text().includes('Decision recorded'); i++) await flush()
      assert.ok(page.text().includes('Decision recorded'), 'the recorded banner renders after the POST')
      assert.ok(page.text().includes('Accept in full recorded for RC-TTST-01'), 'the banner names the decision and the receipt')
      assert.ok(page.$('#rv-decision') === null, 'the decision desk is gone once the decision is recorded')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})

test('ItemDetail: the detail query fetches the item URL the component really builds', async () => {
  const { load, stop } = await startHarness()
  try {
    const ReviewItem = (await load('/src/pages/review/ItemDetail.tsx')).default
    const calls = installFetchStub([{ url: '/v1/review/items/item-7', body: detail({ review_item_id: 'item-7' }) }])
    const qc = makeQueryClient()
    const page = await mountPage(React.createElement(ReviewItem), {
      queryClient: qc,
      path: '/review/items/item-7',
      route: '/review/items/:itemId',
    })
    try {
      for (let i = 0; i < 50 && page.$('#rv-decision') === null; i++) await flush()
      const gets = calls.filter((c) => c.method === 'GET')
      assert.equal(gets.length, 1, 'exactly one detail GET fired')
      assert.equal(gets[0].url, '/v1/review/items/item-7', 'the component fetched its route param item')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})
