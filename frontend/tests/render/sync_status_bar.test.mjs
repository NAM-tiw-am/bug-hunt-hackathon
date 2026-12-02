// Render tests for the workspace SyncStatusBar (F-G-06/07 wiring): the
// deadline poll failure must surface an honest banner with a bounded retry
// button, and the frozen level must show the durable-revision banner. These
// are the exact render states TODO section 4 lists as uncovered.

import { test } from 'node:test'
import { createElement } from 'react'
import { startHarness, assert } from './harness.mjs'
import { renderToString } from 'react-dom/server'

const NOW = 1_700_000_000_000
const SOON = NOW + 2 * 60 * 1000 // 2 min left: inside the 5 min warning lead

function baseSnapshot(over = {}) {
  return {
    phase: 'saved',
    baseRevision: 7,
    lastReceipt: { revision: 7 } ,
    unsentCount: 0,
    attemptInFlight: null,
    conflict: null,
    online: true,
    lastError: null,
    parkedReauth: false,
    ...over,
  }
}

async function loadStatusBar() {
  const { load, stop } = await startHarness()
  try {
    const mod = await load('/src/components/workspace/editor/SyncStatusBar.tsx')
    return { SyncStatusBar: mod.SyncStatusBar, stop }
  } catch (e) {
    await stop()
    throw e
  }
}

test('failed deadline poll renders the honest banner with retry (F-G-06/07)', async () => {
  const { SyncStatusBar, stop } = await loadStatusBar()
  try {
    const html = renderToString(
      createElement(SyncStatusBar, {
        snapshot: baseSnapshot(),
        deadlineMs: SOON,
        nowMs: NOW,
        lease: { expires_at: new Date(SOON + 60000).toISOString() },
        level: 3,
        frozen: false,
        lastDurableRevision: 7,
        onFlushNow: () => {},
        deadlineStatus: { status: 'failed', attempts: 1 },
        onRetryDeadline: () => {},
      }),
    )
    assert.ok(html.includes('Deadline status unavailable'), 'failure banner must render')
    assert.ok(html.includes('countdown may be out of date'), 'honest copy must render')
    assert.ok(html.includes('Retry'), 'retry button must render while attempts remain')
  } finally {
    await stop()
  }
})

test('failed deadline poll hides retry once attempts are exhausted (F-G-06/07)', async () => {
  const { SyncStatusBar, stop } = await loadStatusBar()
  try {
    const html = renderToString(
      createElement(SyncStatusBar, {
        snapshot: baseSnapshot(),
        deadlineMs: SOON,
        nowMs: NOW,
        lease: null,
        level: 3,
        frozen: false,
        lastDurableRevision: 7,
        onFlushNow: () => {},
        deadlineStatus: { status: 'failed', attempts: 3 },
        onRetryDeadline: () => {},
      }),
    )
    assert.ok(html.includes('Deadline status unavailable'), 'failure banner still renders')
    assert.ok(!html.includes('>Retry<'), 'retry button must be gone at the attempt cap')
  } finally {
    await stop()
  }
})

test('frozen level renders the durable-revision banner and disables saving', async () => {
  const { SyncStatusBar, stop } = await loadStatusBar()
  try {
    const html = renderToString(
      createElement(SyncStatusBar, {
        snapshot: baseSnapshot({ phase: 'frozen' }),
        deadlineMs: NOW - 1000,
        nowMs: NOW,
        lease: null,
        level: 4,
        frozen: true,
        lastDurableRevision: 9,
        onFlushNow: () => {},
      }),
    )
    assert.ok(html.includes('Level frozen'), 'frozen banner must render')
    assert.ok(html.includes('revision 9'), 'last durable revision must be stated')
    assert.ok(html.includes('disabled'), 'Save now must be disabled while frozen')
    assert.ok(html.includes('aria-label="Save now"'), 'save button stays labelled for assistive tech')
  } finally {
    await stop()
  }
})

test('near-deadline warning and queued-change chip render from live state', async () => {
  const { SyncStatusBar, stop } = await loadStatusBar()
  try {
    const html = renderToString(
      createElement(SyncStatusBar, {
        snapshot: baseSnapshot({ phase: 'local-only', unsentCount: 2 }),
        deadlineMs: SOON,
        nowMs: NOW,
        lease: { expires_at: new Date(SOON + 60000).toISOString() },
        level: 3,
        frozen: false,
        lastDurableRevision: 7,
        onFlushNow: () => {},
      }),
    )
    assert.ok(html.includes('Deadline approaching'), 'pre-deadline warning must render')
    assert.ok(html.includes('not server-saved'), 'local-only phase label must render')
    assert.ok(html.includes('2 changes queued'), 'queued change count must render')
  } finally {
    await stop()
  }
})
