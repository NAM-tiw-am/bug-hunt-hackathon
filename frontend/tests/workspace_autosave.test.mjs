// Unit tests for src/lib/workspace-sync/autosave.ts — the v3.6 write
// protocol state machine (6.3/6.4/6.6), driven with fake timers and a fake
// sender: debounce 1.5 s idle / 5 s max, one change in flight, UUID ids,
// retry with the SAME id on lost response, receipts, REVISION_CONFLICT two
// choices, offline local-only + replay, 32 KiB admission, freeze discard.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withAutosaveModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/autosave.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

/* ---------- fake clock ---------- */

function makeClock() {
  let nowMs = 1000
  let timers = []
  let nextId = 0
  return {
    now: () => nowMs,
    timers: {
      setTimeout(fn, ms) {
        const id = ++nextId
        timers.push({ id, fn, at: nowMs + ms })
        return id
      },
      clearTimeout(id) {
        timers = timers.filter((t) => t.id !== id)
      },
    },
    advance(ms) {
      nowMs += ms
      const due = timers.filter((t) => t.at <= nowMs).sort((a, b) => a.at - b.at)
      timers = timers.filter((t) => t.at > nowMs)
      for (const timer of due) timer.fn()
    },
  }
}

function makeHarness(mod, { initialRevision = 7 } = {}) {
  const clock = makeClock()
  const events = []
  const engine = new mod.AutosaveEngine({
    workspaceId: 'ws-1',
    initialRevision,
    now: clock.now,
    timers: clock.timers,
    uuid: () => `id-${++makeHarness.counter}`,
    hashFiles: async () => 'deadbeef',
    onPersist: (persist) => events.push({ type: 'persist', persist }),
    onAdoptServerFiles: (files, revision) => events.push({ type: 'adopt', files, revision }),
    onArchiveLoser: (entry) => events.push({ type: 'archive', kind: entry.kind, files: entry.files }),
  })
  const sendLog = []
  const responses = []
  engine.setSender(async (attempt) => {
    sendLog.push(attempt)
    const respond = responses.shift()
    if (!respond) throw new Error('no scripted response')
    return respond(attempt)
  })
  const micro = async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve()
  }
  return { engine, clock, sendLog, responses, events, micro }
}
makeHarness.counter = 0

const SMALL = { 'src/app.py': 'print(1)\n' }
const receiptFor = (attempt, revision) => ({
  client_change_id: attempt.client_change_id,
  workspace_id: 'ws-1',
  revision,
  change_hash: attempt.change_hash,
  committed_at: '2026-12-06T10:00:00.000Z',
})

test('debounce: a change sends only after 1.5 s idle, as a full-document attempt', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.docChanged(SMALL)
    clock.advance(1499)
    assert.equal(sendLog.length, 0, 'must not send before the idle window')
    clock.advance(1)
    await micro()
    assert.equal(sendLog.length, 1)
    const attempt = sendLog[0]
    assert.equal(attempt.base_revision, 7)
    assert.equal(attempt.change_hash, 'deadbeef')
    assert.equal(attempt.recovery, false)
    assert.deepEqual(attempt.files, SMALL, 'the attempt carries the complete file map')
    assert.match(attempt.client_change_id, /^id-\d+$/)
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().baseRevision, 8)
  })
})

test('max interval: continuous typing still saves at most 5 s after the first unsent change', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.docChanged({ f: 'v0' })
    for (let i = 0; i < 4; i++) {
      clock.advance(1000)
      engine.docChanged({ f: `v${i + 1}` })
    }
    // 4 s elapsed since the first change; idle never reached 1.5 s.
    assert.equal(sendLog.length, 0)
    clock.advance(1000)
    await micro()
    assert.equal(sendLog.length, 1, 'the max-interval deadline must fire the save')
    assert.deepEqual(sendLog[0].files, { f: 'v4' }, 'the attempt carries the latest full document')
    assert.ok(engine.snapshot().baseRevision === 7 || engine.snapshot().baseRevision === 8)
  })
})

test('one change in flight: edits during flight queue and send after settlement with the new revision', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    let releaseFirst
    responses.push(async () => new Promise((resolve) => { releaseFirst = resolve }))
    engine.docChanged({ f: 'a' })
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(engine.snapshot().phase, 'sending')
    // New edit while #1 is in flight must NOT send a second change.
    engine.docChanged({ f: 'ab' })
    clock.advance(6000)
    await micro()
    assert.equal(sendLog.length, 1)
    releaseFirst({ ok: true, receipt: receiptFor(sendLog[0], 9) })
    await micro()
    await micro()
    assert.equal(sendLog.length, 2, 'the queued change goes out right after settlement')
    assert.equal(sendLog[1].base_revision, 9, 'base_revision refreshed from the receipt')
    assert.notEqual(sendLog[1].client_change_id, sendLog[0].client_change_id, 'a new change carries a new id')
  })
})

test('lost response: retried with the SAME client_change_id and never appends twice', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async () => ({ ok: false, kind: 'network', message: 'lost response' }))
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(engine.snapshot().phase, 'debouncing')
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 2)
    assert.equal(sendLog[1].client_change_id, sendLog[0].client_change_id, 'same idempotency key on retry')
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().lastReceipt.revision, 8)
  })
})

test('REVISION_CONFLICT (choice 1: take server) halts autosave, adopts the server doc, archives the loser', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro, events } = makeHarness(mod)
    responses.push(async () => ({
      ok: false,
      kind: 'conflict',
      serverDocument: { workspace_id: 'ws-1', revision: 12, state_hash: 'srv-hash', files: { 'src/server.py': 'server\n' } },
    }))
    engine.docChanged({ 'src/mine.py': 'mine\n' })
    clock.advance(1600)
    await micro()
    const snap = engine.snapshot()
    assert.equal(snap.phase, 'conflict')
    assert.notEqual(snap.conflict, null)
    assert.equal(snap.conflict.serverDocument.revision, 12)
    assert.deepEqual(snap.conflict.localFiles, { 'src/mine.py': 'mine\n' })

    // Halted: further edits do not send while the conflict is undecided.
    engine.docChanged({ 'src/mine.py': 'mine2\n' })
    clock.advance(8000)
    await micro()
    assert.equal(sendLog.length, 1)

    // Take server — adopt server files, archive the loser, drop the queue.
    engine.takeServer()
    await micro()
    const adopt = events.find((e) => e.type === 'adopt')
    assert.notEqual(adopt, undefined)
    assert.deepEqual(adopt.files, { 'src/server.py': 'server\n' })
    assert.equal(adopt.revision, 12)
    assert.equal(engine.snapshot().baseRevision, 12)
    // No receipt exists yet (the conflicting attempt never succeeded), so the
    // honest phase is idle/in-sync, not "server-saved".
    assert.equal(engine.snapshot().phase, 'idle')
    const archive = events.find((e) => e.type === 'archive')
    assert.equal(archive.kind, 'conflict-loser', 'the losing document is archived, not deleted')
  })
})

test('REVISION_CONFLICT (choice 2: overwrite with mine) resubmits as a NEW revision against the current base', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, responses, micro, sendLog } = makeHarness(mod)
    responses.push(async () => ({
      ok: false,
      kind: 'conflict',
      serverDocument: { workspace_id: 'ws-1', revision: 12, state_hash: 'srv-hash', files: {} },
    }))
    engine.docChanged({ 'src/mine.py': 'mine\n' })
    clock.advance(1600)
    await micro()
    assert.equal(engine.snapshot().phase, 'conflict')

    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 13) }))
    engine.overwriteWithMine()
    await micro()
    assert.equal(sendLog.length, 2)
    assert.equal(sendLog[1].base_revision, 12, 'resubmits against the server current revision')
    assert.deepEqual(sendLog[1].files, { 'src/mine.py': 'mine\n' }, 'the local full document goes out')
    assert.notEqual(sendLog[1].client_change_id, sendLog[0].client_change_id, 'a deliberate overwrite is a NEW change id')
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().baseRevision, 13)
    assert.equal(engine.snapshot().conflict, null)
  })
})

test('offline: edits stay local-only, labeled so, and replay under the same ids on reconnect', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    engine.setOnline(false)
    engine.docChanged(SMALL)
    clock.advance(8000)
    await micro()
    assert.equal(sendLog.length, 0)
    assert.equal(engine.snapshot().phase, 'local-only')
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.setOnline(true)
    clock.advance(1700)
    await micro()
    assert.equal(sendLog.length, 1, 'reconnect sends the queued change')
    assert.equal(sendLog[0].base_revision, 7, 'the offline edit rides the pre-outage base revision until refreshed')
    assert.equal(engine.snapshot().phase, 'saved')
  })
})

test('enqueueReplay replays stored pendings immediately under their original ids', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, responses, micro, sendLog } = makeHarness(mod)
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 21) }))
    engine.enqueueReplay([{ client_change_id: 'stored-id-1', files: SMALL, queued_at_ms: 0 }])
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(sendLog[0].client_change_id, 'stored-id-1', 'same idempotency key on replay')
    assert.equal(sendLog[0].base_revision, 7)
    assert.equal(engine.snapshot().baseRevision, 21)
  })
})

test('32 KiB admission: oversized full documents are flagged as recovery events', async () => {
  await withAutosaveModule(async (mod) => {
    assert.equal(mod.isNormalAdmission({ f: 'x'.repeat(32 * 1024) }), true)
    assert.equal(mod.isNormalAdmission({ f: 'x'.repeat(32 * 1024 + 1) }), false)
    const big = { 'big.js': 'x'.repeat(40 * 1024) }
    assert.equal(mod.fileMapBytes(big), 40 * 1024)
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.docChanged(big)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog[0].recovery, true, 'a larger full document must use the recovery window')
  })
})

test('freeze: the pre-freeze pending queue is discarded and archived, never silently deleted', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro, events } = makeHarness(mod)
    let release
    responses.push(async () => new Promise((resolve) => { release = resolve }))
    engine.docChanged({ f: 'a' })
    clock.advance(1600)
    await micro()
    engine.docChanged({ f: 'ab' })
    engine.discardPendingQueue()
    const archived = events.filter((e) => e.type === 'archive')
    assert.equal(archived.length, 1)
    assert.equal(archived[0].kind, 'pre-freeze')
    assert.deepEqual(archived[0].files, { f: 'ab' })
    assert.equal(engine.snapshot().phase, 'frozen')
    // The in-flight outcome at the freeze boundary is dropped.
    release({ ok: true, receipt: receiptFor(sendLog[0], 99) })
    await micro()
    assert.equal(engine.snapshot().baseRevision, 7, 'a post-freeze receipt must not advance the client')
  })
})

test('describeSyncPhase gives each protocol state one honest label', async () => {
  await withAutosaveModule(async (mod) => {
    const base = {
      baseRevision: 5,
      lastReceipt: null,
      unsentCount: 0,
      attemptInFlight: null,
      conflict: null,
      online: true,
      lastError: null,
    }
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'saved' }).label, 'Server-saved')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'saved' }).serverSaved, true)
    const local = mod.describeSyncPhase({ ...base, phase: 'local-only', online: false })
    assert.equal(local.label, 'local only, not server-saved')
    assert.equal(local.serverSaved, false)
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'conflict' }).label, 'Conflict — choose a version')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'frozen' }).label, 'Level frozen')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'sending' }).tone, 'info')
  })
})
