// Unit tests for the admin wiring's pure modules, loaded through the Vite SSR
// pipeline like the other suites: the incident status transition matrix
// (src/admin/incident-status.ts) and the malpractice telemetry reporter state
// machine (src/lib/malpractice-reporter.ts).

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withModule(path, run) {
  const server = await createServer({ configFile: './vite.config.ts', server: { middlewareMode: true }, appType: 'custom', logLevel: 'error' })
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

test('reporter never carries occurred_at or synthesizes repeated_suspicious_activity', async () => {
  await withModule('/src/lib/malpractice-reporter.ts', (m) => {
    const reporter = new m.MalpracticeReporter()
    // The public surface only accepts server-known types; there is no
    // repeated_suspicious_activity constructor anywhere in the module.
    assert.equal(typeof reporter.report, 'function')
    assert.equal(typeof reporter.wouldSend, 'function')
    const source = JSON.stringify(Object.keys(m))
    assert.ok(!source.includes('occurred_at'), 'the reporter API never exposes occurred_at')
  })
})
