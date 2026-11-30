// Unit tests for src/lib/workspace-sync/pending-store.ts — the durable
// queue helpers (6.4): reconnect replay plans keep the SAME idempotency keys
// with refreshed base_revision values; history entries are append-only;
// receipts only count when they exist (server-saved definition).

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

test('isServerSaved is true only when the matching durable receipt exists', async () => {
  await withStoreModule((mod) => {
    const receipts = [
      { client_change_id: 'acked', workspace_id: 'ws-1', revision: 7, change_hash: 'h', committed_at: '' },
    ]
    assert.equal(mod.isServerSaved('acked', receipts), true)
    assert.equal(mod.isServerSaved('pending-locally', receipts), false)
    assert.equal(mod.isServerSaved('pending-locally', []), false)
  })
})
