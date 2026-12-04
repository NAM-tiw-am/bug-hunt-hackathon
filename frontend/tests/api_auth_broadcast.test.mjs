// Cross-tab auth broadcast tests (audit Bug 2): the rotated access token must
// never be persisted, and the signal must be tokenless.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'

let viteServer

test.before(async () => {
  viteServer = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, appType: 'custom', hmr: false, ws: false },
    logLevel: 'error',
    optimizeDeps: { noDiscovery: true },
  })
})

test.after(async () => {
  if (viteServer) await viteServer.close()
})

test('refresh broadcasts a tokenless rotation and never writes localStorage', async () => {
  const posted = []
  const storageWrites = []
  globalThis.window = { location: { origin: 'http://test.local' } }
  globalThis.BroadcastChannel = class {
    constructor(name) {
      this.name = name
    }
    postMessage(message) {
      posted.push(message)
    }
    addEventListener() {}
    removeEventListener() {}
    close() {}
  }
  globalThis.localStorage = { setItem: (key, value) => storageWrites.push([key, value]) }
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({ access_token: 'tok-1', expires_at: '', server_time: '' }),
  })

  const mod = await viteServer.ssrLoadModule('/src/lib/api.ts')
  const ok = await mod.refreshSession()

  assert.equal(ok, true)
  assert.equal(storageWrites.length, 0, 'the access token must never reach localStorage')
  assert.equal(posted.length, 1)
  assert.equal(posted[0].reason, 'rotated')
  assert.equal('access_token' in posted[0], false, 'the broadcast must be tokenless')

  delete globalThis.window
  delete globalThis.BroadcastChannel
  delete globalThis.localStorage
  delete globalThis.fetch
})