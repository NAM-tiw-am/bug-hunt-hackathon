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
    server: { middlewareMode: true, ws: false },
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

/** Loads the durable store AND the autosave engine (restore round-trip tests). */
async function withSyncModules(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const store = await server.ssrLoadModule('/src/lib/workspace-sync/pending-store.ts')
    const autosave = await server.ssrLoadModule('/src/lib/workspace-sync/autosave.ts')
    return await run({ store, autosave })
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

/* ---------- MAJOR B: the mount consult (receipts vs the stored queue) ---------- */

const receipt = (id, revision) => ({ client_change_id: id, workspace_id: 'ws-1', revision, change_hash: `h${revision}`, committed_at: '' })
const pending = (id, queuedAtMs) => ({ client_change_id: id, files: { f: `${id}\n` }, base_revision_at_queue: 9, queued_at_ms: queuedAtMs, attempts: 0 })
const SERVER_DOC = { workspace_id: 'ws-1', revision: 11, state_hash: 'srv', files: {} }
const LOCAL_FALLBACK = { workspace_id: 'ws-1', revision: 9, state_hash: null }

test('planMountRestore never replays a pending whose receipt is already durable (acked work)', async () => {
  await withStoreModule((mod) => {
    const restore = mod.planMountRestore(
      [pending('acked-1', 100)],
      [receipt('acked-1', 10)],
      receipt('acked-1', 10),
      SERVER_DOC,
      LOCAL_FALLBACK,
    )
    assert.deepEqual(restore.replayPlan, [], 'an already-acked pending must not replay after the reload')
    assert.equal(restore.ackedRevisionFloor, 10, 'the stored receipt proves revision 10 was reached')
  })
})

test('planMountRestore consults the sync-status receipt when the bounded log pruned it', async () => {
  await withStoreModule((mod) => {
    // The receipt log is pruned against the acked snapshot, so the newest
    // acknowledgment can survive only in the sync-status record.
    const restore = mod.planMountRestore(
      [pending('acked-1', 100)],
      [],
      receipt('acked-1', 10),
      null,
      { workspace_id: 'ws-1', revision: 11, state_hash: null },
    )
    assert.deepEqual(restore.replayPlan, [], 'the status receipt is enough to skip the replay')
    assert.equal(restore.ackedRevisionFloor, 10)
  })
})

test('planMountRestore splits a mixed queue: the acked head is skipped, the trailing change replays', async () => {
  await withStoreModule((mod) => {
    const restore = mod.planMountRestore(
      [pending('acked-1', 100), pending('fresh-2', 900)],
      [receipt('acked-1', 10)],
      null,
      SERVER_DOC,
      LOCAL_FALLBACK,
    )
    assert.equal(restore.replayPlan.length, 1, 'only the change without a receipt replays')
    assert.equal(restore.replayPlan[0].client_change_id, 'fresh-2')
    assert.equal(restore.replayPlan[0].base_revision, 11, 'the replay base refreshes from the server document')
    assert.equal(restore.ackedRevisionFloor, 10)
  })
})

test('planMountRestore normalizes the legacy single-record shape and the unreachable-server fallback', async () => {
  await withStoreModule((mod) => {
    const restore = mod.planMountRestore(
      pending('legacy-1', 100),
      [],
      null,
      null,
      LOCAL_FALLBACK,
    )
    assert.equal(restore.replayPlan.length, 1, 'a legacy single pending record still restores')
    assert.equal(restore.replayPlan[0].client_change_id, 'legacy-1')
    assert.equal(restore.replayPlan[0].base_revision, 9, 'no server document: the replay rides the local base')
    assert.equal(restore.ackedRevisionFloor, 0)
  })
})

test('MINOR 7 + MAJOR B: a whole-queue durable record restores both changes; acked ones stay put', async () => {
  await withSyncModules(async ({ store, autosave }) => {
    // Session 1: the head parks in flight with a lost response (sealed), a
    // second edit queues behind it, and the durable record mirrors BOTH.
    // The head is then acked, which must clear it from the record while the
    // trailing change stays behind.
    const kv = new store.MemorySyncKV()
    let engineIdCounter = 0
    const mkEngine = (initialRevision, sender) => {
      const engine = new autosave.AutosaveEngine({
        workspaceId: 'ws-1',
        initialRevision,
        uuid: () => `id-${++engineIdCounter}`,
        hashFiles: async () => 'deadbeef',
        onPersist: (persist) => {
          if (persist.pending !== undefined) {
            const value = persist.pending
            if (value === null || value.length === 0) {
              void kv.delete('pending:active')
            } else {
              void kv.put(
                'pending:active',
                value.map((entry) => ({
                  client_change_id: entry.client_change_id,
                  files: entry.files,
                  base_revision_at_queue: engine.currentBaseRevision(),
                  queued_at_ms: entry.queued_at_ms,
                  attempts: 0,
                })),
              )
            }
          }
          if (persist.receipt) {
            void kv.put('receipts', store.recordReceipt([], persist.receipt, persist.acked ?? null))
            void kv.put('sync-status', { workspace_id: 'ws-1', lastReceipt: persist.receipt, lastError: null, updatedAtMs: 0 })
          }
        },
      })
      engine.setSender(sender)
      return engine
    }
    const flush = () => new Promise((resolve) => setImmediate(resolve))
    let firstId = null
    let firstTries = 0
    let engine = mkEngine(7, async (attempt) => {
      if (firstId === null) firstId = attempt.client_change_id
      if (attempt.client_change_id === firstId) {
        firstTries += 1
        if (firstTries === 1) {
          // First try of the head: lost response -> the attempt parks SEALED.
          return { ok: false, kind: 'network', message: 'lost response' }
        }
        // The retry (SAME id, SAME original bytes) acks at revision 8.
        return { ok: true, receipt: { client_change_id: attempt.client_change_id, workspace_id: 'ws-1', revision: 8, change_hash: attempt.change_hash, committed_at: '' } }
      }
      // The trailing change parks on a stable rejection (no timer, no ack).
      return { ok: false, kind: 'rejected', code: 'WORKSPACE_LEASE_EXPIRED', message: 'parked' }
    })
    engine.docChanged({ f: 'first\n' })
    // Lost response: the head parks SEALED with its original bytes.
    await engine.flushNow()
    await flush()
    engine.docChanged({ f: 'second\n' })
    let stored = await kv.get('pending:active')
    assert.equal(stored.length, 2, 'the whole queue is durable behind the parked head')
    assert.deepEqual(stored.map((entry) => entry.files), [{ f: 'first\n' }, { f: 'second\n' }])
    // Retry: the head acks at revision 8 -> its receipt clears it from the
    // durable record; the trailing change parks unacked.
    await engine.flushNow()
    await flush()
    await flush()
    stored = await kv.get('pending:active')
    assert.deepEqual(stored.map((entry) => entry.files), [{ f: 'second\n' }], 'the receipt cleared the acked head from the record')

    // Reload simulation: the receipts consult + planMountRestore decide what
    // replays. The receipt log is pruned against the ack (revision 8), so the
    // acknowledgment survives in the sync-status record.
    const receipts = (await kv.get('receipts')) ?? []
    const status = await kv.get('sync-status')
    const restore = store.planMountRestore(stored, receipts, status?.lastReceipt ?? null, null, {
      workspace_id: 'ws-1',
      revision: 8,
      state_hash: null,
    })
    assert.equal(restore.ackedRevisionFloor, 0, 'no STORED pending has a receipt: the acked head was already cleared (the hook bumps its base from the status receipt branch)')
    assert.equal(restore.replayPlan.length, 1, 'only the unacked trailing change replays')
    assert.equal(restore.replayPlan[0].files['f'], 'second\n')

    // Session 2: a fresh engine restores exactly the surviving change on the
    // acked revision floor.
    engine = mkEngine(8, async (attempt) => ({
      ok: true,
      receipt: { client_change_id: attempt.client_change_id, workspace_id: 'ws-1', revision: 8, change_hash: attempt.change_hash, committed_at: '' },
    }))
    engine.enqueueReplay(restore.replayPlan)
    await flush()
    await flush()
    assert.equal(engine.snapshot().baseRevision, 8, 'the restored session builds on the acked revision floor')
    const finalStored = await kv.get('pending:active')
    assert.equal(finalStored, null, 'the restored change acked and cleared the durable record')
  })
})
