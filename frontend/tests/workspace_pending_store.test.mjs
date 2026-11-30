// Unit tests for src/lib/workspace-sync/pending-store.ts  -  the durable
// queue helpers (6.4): reconnect replay plans keep the SAME idempotency keys
// with refreshed base_revision values; history entries are append-only; the
// receipt log is bounded and pruned on every acknowledgment.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withStoreModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/pending-store.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

test('MemorySyncKV stores, reads, lists and deletes values', async () => {
  await withStoreModule(async (mod) => {
    const kv = new mod.MemorySyncKV()
    assert.equal(await kv.get('missing'), null)
    await kv.put('a', { client_change_id: 'x' })
    await kv.put('b', { client_change_id: 'y' })
    assert.deepEqual(await kv.get('a'), { client_change_id: 'x' })
    const all = await kv.getAll()
    assert.equal(all.length, 2)
    await kv.delete('a')
    assert.equal(await kv.get('a'), null)
    assert.equal((await kv.getAll()).length, 1)
  })
})

test('planReplay replays pending changes under the SAME ids with refreshed base_revision', async () => {
  await withStoreModule((mod) => {
    const pending = [
      { client_change_id: 'older', files: { f: 'old' }, base_revision_at_queue: 3, queued_at_ms: 100, attempts: 1 },
      { client_change_id: 'newer', files: { f: 'new' }, base_revision_at_queue: 5, queued_at_ms: 900, attempts: 0 },
    ]
    const plan = mod.planReplay(pending, { workspace_id: 'ws-1', revision: 20, state_hash: 'h', files: {} })
    assert.equal(plan.length, 2)
    assert.deepEqual(plan.map((p) => p.client_change_id), ['older', 'newer'], 'oldest first, original ids preserved')
    for (const entry of plan) {
      assert.equal(entry.base_revision, 20, 'base_revision refreshed to the server revision')
      assert.notEqual(entry.files, undefined)
    }
    assert.equal(plan[0].queued_at_ms, 100, 'queued_at_ms rides the plan (engine debounce timing)')
    assert.equal(plan[0].attempts, 2, 'attempt counter advances on replay')
    assert.equal(plan[1].attempts, 1)
  })
})

test('history entries never overwrite each other (append-only ids)', async () => {
  await withStoreModule((mod) => {
    const a = mod.makeHistoryEntry('conflict-loser', { f: 'a' }, 12, 1000)
    const b = mod.makeHistoryEntry('pre-freeze', { f: 'b' }, null, 1000)
    assert.notEqual(a.id, b.id, 'same-ms entries must not collide')
    assert.equal(a.kind, 'conflict-loser')
    assert.equal(b.kind, 'pre-freeze')
    assert.deepEqual(a.files, { f: 'a' })
  })
})

test('pruneAckedReceipts drops receipts covered by the acked snapshot', async () => {
  await withStoreModule((mod) => {
    const receipts = [
      { client_change_id: 'r1', workspace_id: 'ws-1', revision: 5, change_hash: 'h1', committed_at: '' },
      { client_change_id: 'r2', workspace_id: 'ws-1', revision: 6, change_hash: 'h2', committed_at: '' },
    ]
    const acked = { workspace_id: 'ws-1', revision: 6, state_hash: 'h', files: {}, saved_at_ms: 0 }
    const kept = mod.pruneAckedReceipts(receipts, acked)
    assert.equal(kept.length, 0, 'both receipts are at or below the acked revision')
    const partial = mod.pruneAckedReceipts(receipts, { ...acked, revision: 5 })
    assert.equal(partial.length, 1)
    assert.equal(partial[0].client_change_id, 'r2')
  })
})

test('recordReceipt prunes on ack and keeps the log bounded', async () => {
  await withStoreModule((mod) => {
    const receipt = (id, revision) => ({ client_change_id: id, workspace_id: 'ws-1', revision, change_hash: `h${revision}`, committed_at: '' })
    const acked = (revision) => ({ workspace_id: 'ws-1', revision, state_hash: 'h', files: {}, saved_at_ms: 0 })

    // Prune-on-ack: a receipt covered by the acked snapshot does not linger.
    let log = mod.recordReceipt([], receipt('r1', 5), null)
    assert.equal(log.length, 1)
    log = mod.recordReceipt(log, receipt('r2', 6), acked(5))
    assert.deepEqual(log.map((r) => r.client_change_id), ['r2'], 'receipts at or below the acked revision are pruned')

    // Bounded: a long session cannot grow the log past the cap.
    let grown = []
    for (let revision = 1; revision <= 200; revision++) {
      grown = mod.recordReceipt(grown, receipt(`r${revision}`, revision), null)
    }
    assert.equal(grown.length, mod.MAX_DURABLE_RECEIPTS, 'the receipt log is capped')
    assert.equal(grown[0].client_change_id, `r${200 - mod.MAX_DURABLE_RECEIPTS + 1}`, 'the cap keeps the most recent receipts')

    // Ack + fresh receipt in the same persist: prune first, log stays honest.
    const pruned = mod.recordReceipt(grown, receipt('fresh', 201), acked(201))
    assert.deepEqual(pruned.map((r) => r.revision), [], 'everything covered by the ack is dropped')
  })
})
