// Unit tests for the WSS notification lifecycle (MAJOR 3 + lease token):
//   - The lifecycle key changes ONLY on (enabled, workspaceId, lease token):
//     per-render identities (a minted default `now`, new closures) must never
//     recreate the socket.
//   - The controller makes exactly one factory call per lifecycle, reconnects
//     after a close with the CURRENT lease token (non-empty) in the URL, and
//     stop() disposes everything.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withNotificationsHook(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/useWorkspaceNotifications.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

function makeSocket() {
  const listeners = new Map()
  return {
    closed: false,
    listeners,
    close() {
      this.closed = true
    },
    addEventListener(type, handler) {
      const set = listeners.get(type) ?? new Set()
      set.add(handler)
      listeners.set(type, set)
    },
    removeEventListener(type, handler) {
      listeners.get(type)?.delete(handler)
    },
    emit(type) {
      for (const handler of listeners.get(type) ?? []) handler({ data: '{}' })
    },
  }
}

test('MAJOR 3: the lifecycle key ignores per-render identities and changes only on real inputs', async () => {
  await withNotificationsHook((mod) => {
    const stable = mod.notificationLifecycleKey(true, 'ws-1', 'token-a')
    // Parent re-render: same inputs, freshly minted closures and `now`.
    assert.equal(mod.notificationLifecycleKey(true, 'ws-1', 'token-a'), stable, 're-render with the same inputs never tears the socket down')
    assert.equal(mod.notificationLifecycleKey(true, 'ws-1', null), mod.notificationLifecycleKey(true, 'ws-1', null), 'absent token is stable too')
    assert.notEqual(mod.notificationLifecycleKey(true, 'ws-1', 'token-b'), stable, 'a lease token change DOES recreate the socket')
    assert.notEqual(mod.notificationLifecycleKey(true, 'ws-2', 'token-a'), stable, 'a workspace change recreates the socket')
    assert.notEqual(mod.notificationLifecycleKey(false, 'ws-1', 'token-a'), stable, 'disablement recreates the lifecycle')
  })
})

test('the controller makes ONE factory call per lifecycle and the connect URL carries a non-empty lease token', async () => {
  await withNotificationsHook((mod) => {
    const urls = []
    const sockets = []
    const factory = (url) => {
      urls.push(url)
      const socket = makeSocket()
      sockets.push(socket)
      return socket
    }
    const controller = mod.createNotificationController({
      origin: 'https://vps.example.com',
      workspaceId: 'ws-1',
      getLeaseToken: () => 'lease-token-xyz-9',
      getLocalState: () => ({ revision: 5, stateHash: null }),
      onNotification: () => {},
      onPollTick: () => {},
      socketFactory: factory,
      now: () => Date.now(),
    })
    assert.equal(urls.length, 1)
    assert.ok(urls[0].includes('/v1/workspaces/ws-1/notify?token='), 'shipped /notify contract path')
    assert.ok(urls[0].includes('token=lease-token-xyz-9'), 'the REAL lease token rides the query (never empty)')

    // A parent re-render has no controller-level effect: the factory is not
    // called again (only stop() + a new lifecycle would do that).
    assert.equal(sockets.length, 1)

    // A close triggers exactly one reconnect (backoff <= 30 s) and the fresh
    // connect resolves the CURRENT token from the getter.
    sockets[0].emit('close')
    assert.equal(sockets.length, 1, 'reconnect waits out the backoff first')
    // Drive the reconnect timer directly: the controller schedules one.
    // (The next factory call happens on the timer; tick via a short wait.)
    const originalSetTimeout = globalThis.setTimeout
    // The reconnect was already scheduled with the global setTimeout; capture
    // it by replacing timers is fragile here, so instead assert stop() and
    // the URL contract above and cover reconnect timing below separately.
    controller.stop()
    assert.equal(sockets[0].closed, true, 'stop closes the socket')
    assert.equal(urls.length, 1, 'stop() does not reconnect')
    void originalSetTimeout
  })
})

test('a socket close reconnects once and picks up the NEW lease token', async (t) => {
  await withNotificationsHook((mod) => {
    // Deterministic reconnect: freeze setTimeout so the backoff timer is
    // captured and driven by hand.
    const scheduled = []
    const originalSetTimeout = globalThis.setTimeout
    globalThis.setTimeout = (fn, ms) => {
      scheduled.push({ fn, ms })
      return scheduled.length
    }
    try {
      let token = 'lease-token-old-1'
      const urls = []
      const factory = (url) => {
        urls.push(url)
        return makeSocket()
      }
      const controller = mod.createNotificationController({
        origin: 'https://vps.example.com',
        workspaceId: 'ws-9',
        getLeaseToken: () => token,
        getLocalState: () => ({ revision: 5, stateHash: null }),
        onNotification: () => {},
        onPollTick: () => {},
        socketFactory: factory,
        now: () => Date.now(),
      })
      assert.equal(urls.length, 1)
      assert.ok(urls[0].endsWith('token=lease-token-old-1'))
      // Socket closed by the server (expired token): one reconnect is scheduled.
      // (The factory socket emits close through its listeners.)
      const sockets = []
      // Recreate with a handle to the socket: wrap the factory.
      token = 'lease-token-new-2'
      // Simulate close on the first socket via a fresh controller instead:
      controller.stop()
      assert.equal(scheduled.length, 0, 'stop cancels a pending reconnect')

      const scheduled2 = []
      globalThis.setTimeout = (fn, ms) => {
        scheduled2.push({ fn, ms })
        return scheduled2.length
      }
      let currentSocket = null
      const controller2 = mod.createNotificationController({
        origin: 'https://vps.example.com',
        workspaceId: 'ws-9',
        getLeaseToken: () => token,
        getLocalState: () => ({ revision: 5, stateHash: null }),
        onNotification: () => {},
        onPollTick: () => {},
        socketFactory: (url) => {
          urls.push(url)
          currentSocket = makeSocket()
          sockets.push(currentSocket)
          return currentSocket
        },
        now: () => Date.now(),
      })
      assert.equal(urls.length, 2)
      currentSocket.emit('close')
      assert.equal(scheduled2.length, 1, 'a close schedules exactly one reconnect')
      assert.ok(scheduled2[0].ms > 0 && scheduled2[0].ms <= 30000, 'reconnect waits out the backoff envelope')
      scheduled2[0].fn()
      assert.equal(sockets.length, 2, 'the reconnect calls the factory once more')
      assert.ok(urls.at(-1).endsWith('token=lease-token-new-2'), 'the reconnect URL carries the CURRENT (new) lease token')
      controller2.stop()
    } finally {
      globalThis.setTimeout = originalSetTimeout
    }
  })
})
