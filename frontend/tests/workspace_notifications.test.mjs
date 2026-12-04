// Unit tests for src/lib/workspace-sync/notifications.ts  -  the WSS
// notification client logic (6.3 step 8-9, 6.6): frames carry ONLY
// workspace_id/revision/state_hash and are never trusted as content;
// jittered reconnect backoff; polling fallback policy.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withNotificationsModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/notifications.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

test('valid notification frames parse to exactly the workspace_id/revision/state_hash triple', async () => {
  await withNotificationsModule((mod) => {
    const frame = mod.parseNotificationFrame({
      workspace_id: 'ws-1',
      revision: 42,
      state_hash: 'abc123',
      // Content-looking fields must be DROPPED, never surfaced.
      files: { 'src/evil.py': 'content' },
      document: 'should not exist',
      patch: { from: 0, to: 5 },
    })
    assert.notEqual(frame, null)
    assert.deepEqual(Object.keys(frame).sort(), ['revision', 'state_hash', 'workspace_id'])
    assert.equal(frame.workspace_id, 'ws-1')
    assert.equal(frame.revision, 42)
    assert.equal(frame.state_hash, 'abc123')
    assert.equal('files' in frame, false, 'a frame can never smuggle content into the client')
  })
})

test('malformed frames are dropped, never interpreted', async () => {
  await withNotificationsModule((mod) => {
    assert.equal(mod.parseNotificationFrame(null), null)
    assert.equal(mod.parseNotificationFrame('a string'), null)
    assert.equal(mod.parseNotificationFrame(42), null)
    assert.equal(mod.parseNotificationFrame([]), null)
    assert.equal(mod.parseNotificationFrame({}), null)
    assert.equal(mod.parseNotificationFrame({ workspace_id: 'ws-1', revision: '42', state_hash: 'h' }), null)
    assert.equal(mod.parseNotificationFrame({ workspace_id: 'ws-1', revision: 1.5, state_hash: 'h' }), null)
    assert.equal(mod.parseNotificationFrame({ workspace_id: 'ws-1', revision: -1, state_hash: 'h' }), null)
    assert.equal(mod.parseNotificationFrame({ revision: 3, state_hash: 'h' }), null)
    assert.equal(mod.parseNotificationFrame({ workspace_id: '', revision: 3, state_hash: 'h' }), null)
    assert.equal(mod.parseNotificationFrame({ workspace_id: 'ws-1', revision: 3 }), null)
  })
})

test('a frame triggers a fetch only when it advances the client or the hashes diverge', async () => {
  await withNotificationsModule((mod) => {
    const frame = { workspace_id: 'ws-1', revision: 10, state_hash: 'h10' }
    assert.equal(mod.frameRequiresFetch(frame, 9, null), true, 'newer revision always fetches')
    assert.equal(mod.frameRequiresFetch(frame, 10, 'h9'), true, 'same revision, diverged hash = convergence check')
    assert.equal(mod.frameRequiresFetch(frame, 10, 'h10'), false, 'already converged')
    assert.equal(mod.frameRequiresFetch(frame, 11, 'h10'), false, 'client is ahead; nothing to do')
    assert.equal(mod.convergedToServer('h10', 'h10'), true)
    assert.equal(mod.convergedToServer(null, 'h10'), false)
    assert.equal(mod.convergedToServer('h11', 'h10'), false)
  })
})

test('backoff is exponential with jitter, capped at 30 s, deterministic with injected rand', async () => {
  await withNotificationsModule((mod) => {
    assert.equal(mod.nextBackoffMs(1, 0), 1000)
    assert.equal(mod.nextBackoffMs(2, 0), 2000)
    assert.equal(mod.nextBackoffMs(3, 0), 4000)
    assert.equal(mod.nextBackoffMs(6, 0), 30000, 'capped')
    assert.equal(mod.nextBackoffMs(10, 0), 30000)
    assert.equal(mod.nextBackoffMs(1, 1), 1400, 'full jitter is +40 percent')
    assert.equal(mod.nextBackoffMs(2, 1), 2800)
    assert.equal(mod.nextBackoffMs(6, 1), 30000, 'the cap bounds the final delay even under full jitter')
    assert.ok(mod.nextBackoffMs(1, 0.5) > 1000 && mod.nextBackoffMs(1, 0.5) < 1400)
  })
})

test('the transport degrades to polling after repeated failures and returns on open', async () => {
  await withNotificationsModule((mod) => {
    assert.equal(mod.WS_FALLBACK_AFTER_FAILURES, 3)
    let state = mod.nextTransportState('connecting', 'error')
    assert.equal(state, 'connecting')
    state = mod.nextTransportState(state, 'close')
    assert.equal(state, 'reconnecting')
    state = mod.nextTransportState(state, 'close')
    state = mod.nextTransportState(state, 'poll-start')
    assert.equal(state, 'polling', 'the hook starts polling at the third failure')
    assert.equal(mod.nextTransportState('polling', 'close'), 'polling', 'a socket close while polling keeps polling')
    state = mod.nextTransportState(state, 'open')
    assert.equal(state, 'open', 'a healthy socket promotes back off the fallback')
    assert.equal(mod.nextTransportState(state, 'shutdown'), 'closed')
  })
})

test('polling cadence: first tick immediate, then one per interval', async () => {
  await withNotificationsModule((mod) => {
    assert.equal(mod.pollDue(1000, null), true, 'the first poll fires immediately')
    assert.equal(mod.pollDue(1000, 0, 10000), false)
    assert.equal(mod.pollDue(9000, 0, 10000), false)
    assert.equal(mod.pollDue(10000, 0, 10000), true)
    assert.equal(mod.WS_POLL_INTERVAL_MS, 10000)
  })
})

test('the notification URL is same-origin ws(s) with the lease token in the query (shipped /notify contract)', async () => {
  await withNotificationsModule((mod) => {
    assert.equal(
      mod.workspaceNotificationWsUrl('https://vps.example.com', 'ws 1', 'lease-tok'),
      'wss://vps.example.com/v1/workspaces/ws%201/notify?token=lease-tok',
    )
    assert.equal(
      mod.workspaceNotificationWsUrl('http://127.0.0.1:8100', 'ws-9', ''),
      'ws://127.0.0.1:8100/v1/workspaces/ws-9/notify?token=',
    )
  })
})
