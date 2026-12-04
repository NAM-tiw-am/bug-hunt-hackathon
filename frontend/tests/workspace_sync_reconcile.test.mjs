// Unit tests for the server reconcile gate (MAJOR 4): adopting the server
// document while a PATCH is in flight (or while changes are queued) would
// guarantee a REVISION_CONFLICT, so adoption requires a quiet engine.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withSyncModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/useWorkspaceSync.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

test('MAJOR 4: reconcile adopts only when the doc advances the revision and nothing is in flight or queued', async () => {
  await withSyncModule((mod) => {
    const state = (over = {}) => ({ phase: 'saved', attemptInFlight: null, unsentCount: 0, ...over })

    assert.equal(mod.canAdoptServerDocument(10, 9, state()), true, 'quiet engine + newer server revision: adopt')
    assert.equal(mod.canAdoptServerDocument(9, 9, state()), false, 'same revision: nothing to adopt')
    assert.equal(mod.canAdoptServerDocument(8, 9, state()), false, 'older server revision: never adopt')

    assert.equal(
      mod.canAdoptServerDocument(10, 9, state({ attemptInFlight: { client_change_id: 'id-1' } })),
      false,
      'an in-flight PATCH races the adoption -> skip (reconcile runs again later)',
    )
    assert.equal(
      mod.canAdoptServerDocument(10, 9, state({ unsentCount: 1 })),
      false,
      'queued unsent changes: do not clobber the local queue',
    )
    assert.equal(
      mod.canAdoptServerDocument(10, 9, state({ phase: 'conflict' })),
      false,
      'an undecided conflict must not be overwritten by an adopt',
    )
    assert.equal(
      mod.canAdoptServerDocument(10, 9, state({ phase: 'frozen' })),
      false,
      'a frozen level never adopts',
    )
    assert.equal(
      mod.canAdoptServerDocument(10, 9, state({ phase: 'debouncing' })),
      true,
      'other phases with a quiet engine adopt normally',
    )
  })
})
