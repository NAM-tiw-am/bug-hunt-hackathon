// Unit tests for the admin wiring's pure modules, loaded through the Vite SSR
// pipeline like the other suites: the incident status transition matrix
// (src/admin/incident-status.ts) and the malpractice telemetry reporter state
// machine (src/lib/malpractice-reporter.ts).

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withModule(path, run) {
  const server = await createServer({ configFile: './vite.config.ts', server: { middlewareMode: true, ws: false }, appType: 'custom', logLevel: 'error' })
  try {
    const mod = await server.ssrLoadModule(path)
    await run(mod)
  } finally {
    await server.close()
  }
}

test('status matrix mirrors the server: legal transitions allowed, illegal refused', async () => {
  await withModule('/src/admin/incident-status.ts', (m) => {
    assert.equal(m.canTransition('new', 'under_review'), true)
    assert.equal(m.canTransition('new', 'dismissed'), true)
    assert.equal(m.canTransition('new', 'confirmed'), false, 'new cannot jump to confirmed')
    assert.equal(m.canTransition('under_review', 'confirmed'), true)
    assert.equal(m.canTransition('confirmed', 'under_review'), true)
    assert.equal(m.canTransition('confirmed', 'dismissed'), true)
    assert.equal(m.canTransition('dismissed', 'under_review'), true)
    assert.equal(m.canTransition('dismissed', 'confirmed'), false)
    assert.equal(m.canTransition('action_taken', 'under_review'), false, 'action_taken is terminal')
    assert.equal(m.canTransition('action_taken', 'action_taken'), false)
  })
})

test('status helpers recognize every server status and severity value', async () => {
  await withModule('/src/admin/incident-status.ts', (m) => {
    for (const s of ['new', 'under_review', 'confirmed', 'dismissed', 'action_taken']) {
      assert.equal(m.isIncidentStatus(s), true)
    }
    assert.equal(m.isIncidentStatus('pending'), false)
    for (const s of ['low', 'medium', 'high', 'critical']) {
      assert.equal(m.isIncidentSeverity(s), true)
    }
    assert.equal(m.isIncidentSeverity('blocker'), false)
    assert.deepEqual([...m.INCIDENT_STATUSES], ['new', 'under_review', 'confirmed', 'dismissed', 'action_taken'])
  })
})

const T0 = 1_000_000_000

function freshReporter(m) {
  return m.createReporterState()
}

test('reporter coalesces same-type events within 5 seconds but allows other types', async () => {
  await withModule('/src/lib/malpractice-reporter.ts', (m) => {
    const s0 = freshReporter(m)
    assert.equal(m.shouldSend(s0, 'clipboard_copy', T0), true)
    const s1 = m.recordSend(s0, 'clipboard_copy', T0)
    assert.equal(m.shouldSend(s1, 'clipboard_copy', T0 + 4_999), false, 'same type inside the coalesce window')
    assert.equal(m.shouldSend(s1, 'clipboard_copy', T0 + 5_000), true, 'window elapsed')
    assert.equal(m.shouldSend(s1, 'clipboard_paste', T0 + 1), true, 'a different type is never coalesced away')
  })
})

test('reporter bucket drops events past 30 per rolling minute', async () => {
  await withModule('/src/lib/malpractice-reporter.ts', (m) => {
    let s = freshReporter(m)
    // Thirty distinct types one second apart: the per-type coalesce window
    // never triggers, so only the bucket gates the sends.
    for (let i = 0; i < m.MAX_EVENTS_PER_MINUTE; i++) {
      const type = `type_${i}`
      const t = T0 + i * 1_000
      assert.equal(m.shouldSend(s, type, t), true, `send ${i + 1} inside the bucket`)
      s = m.recordSend(s, type, t)
    }
    assert.equal(m.shouldSend(s, 'clipboard_copy', T0 + 30_500), false, 'bucket is full')
    assert.equal(m.shouldSend(s, 'clipboard_copy', s.windowStart + 59_999), false, 'still full before the window resets')
    assert.equal(m.shouldSend(s, 'clipboard_copy', s.windowStart + 60_000), true, 'bucket resets after a minute')
  })
})

test('reporter backs off for 60 seconds after a 429 and recovers', async () => {
  await withModule('/src/lib/malpractice-reporter.ts', (m) => {
    const s0 = freshReporter(m)
    const backoffUntil = T0 + m.RATE_LIMIT_BACKOFF_MS
    const s1 = { ...s0, backoffUntil }
    assert.equal(m.shouldSend(s1, 'clipboard_copy', backoffUntil - 1), false, 'suppressed during backoff')
    assert.equal(m.shouldSend(s1, 'clipboard_copy', backoffUntil), true, 'recovers exactly at the deadline')
  })
})

// Stub the global fetch so the fire-and-forget POST issued through api()
// (SSR: api() calls the global fetch with the path as-is and a JSON-stringified
// body) lands in `calls` instead of the network. Returns the restore function.
function stubFetch(calls) {
  const realFetch = globalThis.fetch
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), body: init && init.body ? JSON.parse(init.body) : null })
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
  return () => {
    globalThis.fetch = realFetch
  }
}

test('reporter posts the real body: type, sliced detail, metadata, never occurred_at', async () => {
  await withModule('/src/lib/malpractice-reporter.ts', async (m) => {
    const calls = []
    const restoreFetch = stubFetch(calls)
    try {
      const reporter = new m.MalpracticeReporter()
      reporter.report('clipboard_paste', { detail: 'x'.repeat(1500), metadata: { length: 250 } })
      // report() is fire-and-forget: give the POST a tick to land
      await new Promise((resolve) => setTimeout(resolve, 20))
      assert.equal(calls.length, 1, 'exactly one POST leaves the reporter')
      assert.ok(calls[0].url.includes('/v1/malpractice/events'))
      // detail is sliced to 1000 chars, metadata passes through unchanged,
      // and occurred_at never rides along (the server records its own time)
      assert.deepEqual(calls[0].body, { type: 'clipboard_paste', detail: 'x'.repeat(1000), metadata: { length: 250 } })
      assert.ok(!('occurred_at' in calls[0].body), 'occurred_at must never be sent')
    } finally {
      restoreFetch()
    }
  })
})

test('repeated_suspicious_activity is never sent (runtime allow-list)', async () => {
  await withModule('/src/lib/malpractice-reporter.ts', async (m) => {
    assert.deepEqual(
      [...m.MALPRACTICE_EVENT_TYPES],
      ['clipboard_copy', 'clipboard_paste', 'ctrl_c', 'ctrl_v', 'ctrl_shift_i', 'other'],
    )
    const calls = []
    const restoreFetch = stubFetch(calls)
    try {
      const reporter = new m.MalpracticeReporter()
      // A JS call site bypasses the compile-time union, so only the runtime
      // allow-list inside report() can stop the send.
      reporter.report('repeated_suspicious_activity')
      await new Promise((resolve) => setTimeout(resolve, 20))
      assert.equal(calls.length, 0, 'the allow-list guard must drop the unknown type before fetch')
    } finally {
      restoreFetch()
    }
  })
})
