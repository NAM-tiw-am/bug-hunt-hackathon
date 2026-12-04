// Unit tests for src/lib/workspace-sync/autosave.ts  -  the v3.6 write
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
    server: { middlewareMode: true, ws: false },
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
    // Retry 1 rides the jittered backoff (1.5 s base + up to 40 percent).
    clock.advance(mod.NETWORK_RETRY_BASE_MS * (1 + mod.NETWORK_RETRY_JITTER_FACTOR) + 100)
    await micro()
    assert.equal(sendLog.length, 2)
    assert.equal(sendLog[1].client_change_id, sendLog[0].client_change_id, 'same idempotency key on retry')
    assert.equal(sendLog[1].change_bytes, sendLog[0].change_bytes, 'the retry carries the SAME sealed bytes')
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

    // Take server  -  adopt server files, archive the loser, drop the queue.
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
      parkedReauth: false,
    }
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'saved' }).label, 'Server-saved')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'saved' }).serverSaved, true)
    const local = mod.describeSyncPhase({ ...base, phase: 'local-only', online: false })
    assert.equal(local.label, 'local only, not server-saved')
    assert.equal(local.serverSaved, false)
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'conflict' }).label, 'Conflict: choose a version')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'frozen' }).label, 'Level frozen')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'sending' }).tone, 'info')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'error' }).label, 'Save failed')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'error', parkedReauth: true }).label, 'Reauthorization required')
    assert.equal(mod.describeSyncPhase({ ...base, phase: 'error', parkedReauth: true }).tone, 'warn')
  })
})

/* ---------- MAJOR 1: sealed parked/replayed attempts ---------- */

test('MAJOR 1: a parked lost-response attempt is sealed; typing mints a NEW id and the retry keeps the ORIGINAL bytes', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    // Attempt 1 goes out and the response is lost; the attempt parks (sealed).
    responses.push(async () => ({ ok: false, kind: 'network', message: 'lost response' }))
    engine.docChanged({ f: 'original\n' })
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    const originalId = sendLog[0].client_change_id
    const originalBytes = sendLog[0].change_bytes

    // Typing continues while the attempt is parked: it must NOT mutate the
    // parked id; a new queued change carries the new content.
    engine.docChanged({ f: 'original+typed\n' })
    assert.equal(engine.snapshot().unsentCount, 2, 'parked head + new change')

    // The retry sends the SEALED ORIGINAL bytes under the ORIGINAL id.
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 9) }))
    clock.advance(mod.NETWORK_RETRY_CAP_MS)
    await micro()
    await micro()
    assert.equal(sendLog.length, 3)
    assert.equal(sendLog[1].client_change_id, originalId, 'replay keeps the same idempotency key')
    assert.equal(sendLog[1].change_bytes, originalBytes, 'replay sends the ORIGINAL sealed bytes, not the newer content')
    assert.notEqual(sendLog[2].client_change_id, originalId, 'the new content travels under a NEW id')
    assert.equal(sendLog[2].change_bytes, mod.serializeFileMap({ f: 'original+typed\n' }), 'the new content rides its own id')
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().baseRevision, 9)
  })
})

test('MAJOR 1: replayed pending entries are sealed; concurrent edits mint new ids behind them', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    // A stored pending change replays under its original id (6.4).
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 21) }))
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 22) }))
    engine.enqueueReplay([{ client_change_id: 'stored-1', files: SMALL, queued_at_ms: 0 }])
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(sendLog[0].client_change_id, 'stored-1')
    const storedBytes = sendLog[0].change_bytes

    // Typing during the replay debounce must not mutate the sealed entry.
    engine.docChanged({ 'src/app.py': 'print(2)\n' })
    clock.advance(mod.NETWORK_RETRY_CAP_MS)
    await micro()
    await micro()
    assert.equal(sendLog.length, 2)
    assert.equal(sendLog[1].client_change_id !== 'stored-1', true, 'the new edit got a fresh id')
    assert.equal(sendLog[1].change_bytes, mod.serializeFileMap({ 'src/app.py': 'print(2)\n' }))
    assert.equal(sendLog[0].change_bytes, storedBytes, 'the replay kept its original bytes')
  })
})

/* ---------- MAJOR 2: network retry backoff + error phase ---------- */

test('MAJOR 2: network retries back off exponentially (intervals grow)', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async () => ({ ok: false, kind: 'network', message: 'lost 1' }))
    responses.push(async () => ({ ok: false, kind: 'network', message: 'lost 2' }))
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1, 'first send out')
    // Retry 1 arrives within [1.5, 2.1] s: not at 1.4 s, present by 2.2 s.
    clock.advance(1400)
    await micro()
    assert.equal(sendLog.length, 1, 'backoff delay 1 is at least the 1.5 s base')
    clock.advance(800)
    await micro()
    assert.equal(sendLog.length, 2, 'retry 1 fired inside the jittered envelope')
    // Retry 2 is attempt 2: at least 3.0 s (2x base). Not at 2.9 s, on by 4.3 s.
    clock.advance(2900)
    await micro()
    assert.equal(sendLog.length, 2, 'backoff delay 2 grows past 2x base')
    clock.advance(1400)
    await micro()
    assert.equal(sendLog.length, 3, 'retry 2 fired')
    assert.equal(sendLog[2].client_change_id, sendLog[1].client_change_id, 'backoff retries keep the same id')
  })
})

test('MAJOR 2: the retry budget is capped; the engine parks in the error phase and flushNow restarts it', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    for (let i = 0; i < mod.MAX_NETWORK_RETRY_ATTEMPTS; i++) {
      responses.push(async () => ({ ok: false, kind: 'network', message: `lost ${i + 1}` }))
    }
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    // Drain the whole retry budget: advance far past every backoff step.
    for (let i = 1; i < mod.MAX_NETWORK_RETRY_ATTEMPTS; i++) {
      clock.advance(mod.NETWORK_RETRY_CAP_MS)
      await micro()
    }
    assert.equal(sendLog.length, mod.MAX_NETWORK_RETRY_ATTEMPTS, 'one initial send + retries, then silence')
    assert.equal(engine.snapshot().phase, 'error', 'the budget exhausted -> error phase')
    assert.notEqual(engine.snapshot().lastError, null)
    assert.equal(engine.snapshot().parkedReauth, false, 'a network stall is not a reauthorization state')
    // No hot retry after the cap: time keeps passing, nothing sends.
    clock.advance(mod.NETWORK_RETRY_CAP_MS * 4)
    await micro()
    assert.equal(sendLog.length, mod.MAX_NETWORK_RETRY_ATTEMPTS, 'no timer is armed after the cap')
    // An explicit save restarts the budget.
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.flushNow()
    await micro()
    assert.equal(sendLog.length, mod.MAX_NETWORK_RETRY_ATTEMPTS + 1)
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().lastError, null)
  })
})

/* ---------- BLOCKER: stable rejections park instead of hot-retrying ---------- */

test('stable rejection (lease expired) parks with no timer; re-authorization resumes it with the same id', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async () => ({ ok: false, kind: 'rejected', code: 'WORKSPACE_LEASE_EXPIRED', message: 'lease expired; reauthorize' }))
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    const parkedId = sendLog[0].client_change_id
    const parkedBytes = sendLog[0].change_bytes
    assert.equal(engine.snapshot().phase, 'error')
    assert.equal(engine.snapshot().parkedReauth, true, 'the explicit waiting-for-reauthorization state')
    assert.notEqual(engine.snapshot().lastError, null)
    // No hot retry: time passes, nothing is sent.
    clock.advance(60000)
    await micro()
    assert.equal(sendLog.length, 1, 'a stable rejection must never hot-retry')
    // Typing keeps working and does not mutate the parked attempt.
    engine.docChanged({ f: 'typed\n' })
    clock.advance(60000)
    await micro()
    assert.equal(sendLog.length, 1, 'still parked: typing does not un-park a lease rejection')
    // Lease re-authorization arrives: the parked attempt is flushed with the
    // SAME id and ORIGINAL bytes; the typed edit follows under its own id.
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 9) }))
    engine.resumeParked()
    await micro()
    await micro()
    assert.equal(sendLog.length, 3)
    assert.equal(sendLog[1].client_change_id, parkedId)
    assert.equal(sendLog[1].change_bytes, parkedBytes, 'the parked attempt replays its sealed bytes')
    assert.equal(sendLog[2].change_bytes, mod.serializeFileMap({ f: 'typed\n' }), 'the typed edit saved after the parked one')
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().parkedReauth, false)
  })
})

test('a stable non-lease rejection parks as an error and waits for user action, not a timer', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async () => ({ ok: false, kind: 'idempotency', code: 'IDEMPOTENCY_CONFLICT', message: 'bytes differ for this id' }))
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(engine.snapshot().phase, 'error')
    assert.equal(engine.snapshot().parkedReauth, false, 'an idempotency conflict is not recoverable by re-auth')
    clock.advance(60000)
    await micro()
    assert.equal(sendLog.length, 1, 'no hot retry on a replay-dead pair')
    assert.match(engine.snapshot().lastError, /IDEMPOTENCY_CONFLICT/)
  })
})

/* ---------- MINOR 7: the whole queue is durable ---------- */

test('MINOR 7: the durable pending record mirrors the WHOLE queue, not just the head', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro, events } = makeHarness(mod)
    // The head goes in flight; a further edit queues behind it in memory and
    // must be durable too (a crash here previously lost it).
    let release
    responses.push(async () => new Promise((resolve) => { release = resolve }))
    engine.docChanged({ f: 'head\n' })
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    engine.docChanged({ f: 'head+typed\n' })
    const persistEvents = events.filter((e) => e.type === 'persist' && e.persist.pending !== undefined)
    assert.ok(persistEvents.length > 0)
    for (const event of persistEvents) {
      assert.ok(Array.isArray(event.persist.pending), 'the pending persist is always the whole queue array')
    }
    const durable = persistEvents.at(-1).persist.pending
    assert.equal(durable.length, 2, 'the in-flight head AND the queued edit are durable')
    assert.equal(durable[0].client_change_id, sendLog[0].client_change_id, 'the head rides inside the array')
    assert.notEqual(durable[1].client_change_id, sendLog[0].client_change_id, 'the trailing change has its own id')
    assert.deepEqual(durable[1].files, { f: 'head+typed\n' })

    // Simulated reload: a fresh engine replays the durable records; BOTH
    // changes are restored under their original ids, head first.
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    release({ ok: true, receipt: receiptFor(sendLog[0], 8) })
    await micro()
    await micro()
    const restored = makeHarness(mod, { initialRevision: 8 })
    restored.responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 9) }))
    restored.responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 10) }))
    restored.engine.enqueueReplay(
      durable.map((entry) => ({ client_change_id: entry.client_change_id, files: entry.files, queued_at_ms: entry.queued_at_ms, base_revision: 8 })),
    )
    await restored.micro()
    await restored.micro()
    assert.equal(restored.sendLog.length, 2, 'both queued changes survive the reload')
    assert.equal(restored.sendLog[0].client_change_id, durable[0].client_change_id)
    assert.equal(restored.sendLog[1].client_change_id, durable[1].client_change_id)
    assert.equal(restored.engine.snapshot().baseRevision, 10)
  })
})

/* ---------- MAJOR B: receipts vs the durable pending record ---------- */

test('MAJOR B: the receipt clears its change from the durable pending record (trailing entries stay)', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro, events } = makeHarness(mod)
    let release
    responses.push(async () => new Promise((resolve) => { release = resolve }))
    engine.docChanged({ f: 'head\n' })
    clock.advance(1600)
    await micro()
    engine.docChanged({ f: 'head+typed\n' })
    release({ ok: true, receipt: receiptFor(sendLog[0], 8) })
    await micro()
    await micro()
    const ackPersist = events.find((e) => e.type === 'persist' && e.persist.receipt)
    assert.notEqual(ackPersist, undefined, 'the receipt is persisted')
    assert.equal(ackPersist.persist.acked.revision, 8)
    assert.equal(ackPersist.persist.pending.length, 1, 'the acked head left the durable record')
    assert.deepEqual(ackPersist.persist.pending[0].files, { f: 'head+typed\n' }, 'the trailing change stays durable')

    // With nothing queued behind it, the same persist empties the record:
    // a reload finds nothing to replay.
    const { engine: engine2, clock: clock2, sendLog: sendLog2, responses: responses2, micro: micro2, events: events2 } = makeHarness(mod)
    responses2.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine2.docChanged(SMALL)
    clock2.advance(1600)
    await micro2()
    const ackPersist2 = events2.find((e) => e.type === 'persist' && e.persist.receipt)
    assert.notEqual(ackPersist2, undefined)
    assert.deepEqual(ackPersist2.persist.pending, [], 'an acked lone head clears the durable record')
    assert.equal(sendLog2.length, 1)
    assert.equal(engine2.snapshot().phase, 'saved')
  })
})

test('MAJOR B: a replayed original receipt (teammate advanced meanwhile) never regresses the base revision', async () => {
  await withAutosaveModule(async (mod) => {
    // The page opened with the server's CURRENT revision 11: change id
    // 'stored-1' was already acked at revision 10, and a teammate advanced
    // the workspace to 11 meanwhile. The dedupe replay returns the ORIGINAL
    // receipt (revision 10); the base must stay >= 11, never drop to 10.
    const { engine, responses, micro, sendLog, clock } = makeHarness(mod, { initialRevision: 11 })
    responses.push(async (attempt) => ({
      ok: true,
      receipt: { client_change_id: attempt.client_change_id, workspace_id: 'ws-1', revision: 10, change_hash: attempt.change_hash, committed_at: '2026-12-06T10:00:00.000Z' },
    }))
    engine.enqueueReplay([{ client_change_id: 'stored-1', files: SMALL, queued_at_ms: 0, base_revision: 11 }])
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(sendLog[0].base_revision, 11, 'the replay rides the refreshed (current) base')
    assert.equal(sendLog[0].client_change_id, 'stored-1')
    assert.equal(engine.snapshot().baseRevision, 11, 'the original receipt revision 10 must NOT regress the base')
    // The next edit builds on the un-regressed base.
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 12) }))
    engine.docChanged({ f: 'next\n' })
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 2)
    assert.equal(sendLog[1].base_revision, 11, 'the next change builds on the advanced base, not the regressed one')
    assert.equal(engine.snapshot().baseRevision, 12)
    assert.equal(engine.snapshot().phase, 'saved')
  })
})

/* ---------- NIT: quota/backpressure retries ride the bounded discipline ---------- */

test('quota/backpressure retries are capped and park in the error phase like the network path', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    for (let i = 0; i < mod.MAX_NETWORK_RETRY_ATTEMPTS; i++) {
      responses.push(async () => ({ ok: false, kind: 'quota', code: 'WORKSPACE_BACKPRESSURE', retryAfterMs: 0, message: 'slow down' }))
    }
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    assert.equal(engine.snapshot().phase, 'debouncing')
    // Drain the whole quota budget: advance far past every backoff step.
    for (let i = 1; i < mod.MAX_NETWORK_RETRY_ATTEMPTS; i++) {
      clock.advance(mod.NETWORK_RETRY_CAP_MS + 1000)
      await micro()
      assert.equal(sendLog[i].client_change_id, sendLog[0].client_change_id, 'the backpressure retry keeps the SAME id')
      assert.equal(sendLog[i].change_bytes, sendLog[0].change_bytes, 'the backpressure retry keeps the ORIGINAL sealed bytes')
    }
    assert.equal(sendLog.length, mod.MAX_NETWORK_RETRY_ATTEMPTS, 'one initial send + capped retries, then silence')
    assert.equal(engine.snapshot().phase, 'error', 'the exhausted budget parks in the error phase')
    assert.match(engine.snapshot().lastError, /quota/)
    // No unbounded retrying: time keeps passing, nothing sends.
    clock.advance(mod.NETWORK_RETRY_CAP_MS * 4)
    await micro()
    assert.equal(sendLog.length, mod.MAX_NETWORK_RETRY_ATTEMPTS, 'no timer is armed after the quota cap')
    // An explicit save restarts the budget (same discipline as the network path).
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.flushNow()
    await micro()
    assert.equal(sendLog.length, mod.MAX_NETWORK_RETRY_ATTEMPTS + 1)
    assert.equal(engine.snapshot().phase, 'saved')
    assert.equal(engine.snapshot().lastError, null)
  })
})

test('a quota Retry-After hint is honored as the floor of the backoff delay', async () => {
  await withAutosaveModule(async (mod) => {
    const { engine, clock, sendLog, responses, micro } = makeHarness(mod)
    responses.push(async () => ({ ok: false, kind: 'quota', code: 'WORKSPACE_BACKPRESSURE', retryAfterMs: 10000, message: 'back off' }))
    responses.push(async (attempt) => ({ ok: true, receipt: receiptFor(attempt, 8) }))
    engine.docChanged(SMALL)
    clock.advance(1600)
    await micro()
    assert.equal(sendLog.length, 1)
    // The 1.5 s debounce/backoff would fire well before 10 s; the hint pins it.
    clock.advance(9500)
    await micro()
    assert.equal(sendLog.length, 1, 'the Retry-After hint keeps the engine waiting')
    clock.advance(500)
    await micro()
    assert.equal(sendLog.length, 2, 'the retry fires exactly after the hinted delay')
    assert.equal(engine.snapshot().phase, 'saved')
  })
})
