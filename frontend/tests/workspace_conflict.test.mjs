// Unit tests for src/lib/workspace-sync/conflict.ts — the REVISION_CONFLICT
// choice state machine (6.3 step 11): exactly two explicit choices, no
// automatic merge, deliberate action required, losing document preserved.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withConflictModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/conflict.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

function detectedState(mod) {
  return mod.conflictDetected({
    serverRevision: 14,
    serverStateHash: 'srv-hash',
    serverFiles: { 'src/server.py': 'server\n' },
    localFiles: { 'src/mine.py': 'mine\n' },
    failedChangeId: 'id-9',
  })
}

test('there are EXACTLY two choices and nothing else', async () => {
  await withConflictModule((mod) => {
    assert.equal(mod.CONFLICT_CHOICES.length, 2)
    assert.deepEqual([...mod.CONFLICT_CHOICES], ['take-server', 'overwrite-mine'])
    assert.equal(mod.choiceLabel('take-server'), 'Take server version')
    assert.equal(mod.choiceLabel('overwrite-mine'), 'Overwrite with mine')
  })
})

test('detected -> choose -> applied -> resolved follows the two-choice protocol', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    assert.equal(state.phase, 'detected')
    assert.equal(state.choice, null)
    assert.equal(state.resolvedRevision, null)

    const applying = mod.reduceConflict(state, { type: 'choose', choice: 'take-server' })
    assert.equal(applying.phase, 'applying')
    assert.equal(applying.choice, 'take-server')

    const resolved = mod.reduceConflict(applying, { type: 'applied', revision: 14 })
    assert.equal(resolved.phase, 'resolved')
    assert.equal(resolved.resolvedRevision, 14)

    const dismissed = mod.reduceConflict(resolved, { type: 'dismissed' })
    assert.equal(dismissed.phase, 'none')
    assert.equal(mod.canChoose(dismissed, 'take-server'), false)
  })
})

test('overwrite-with-mine is a first-class choice with its own detail copy', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    const applying = mod.reduceConflict(state, { type: 'choose', choice: 'overwrite-mine' })
    assert.equal(applying.phase, 'applying')
    assert.equal(applying.choice, 'overwrite-mine')
    const resolved = mod.reduceConflict(applying, { type: 'applied', revision: 15 })
    assert.equal(resolved.resolvedRevision, 15)
    assert.match(mod.choiceDetail(state, 'overwrite-mine'), /new revision/)
    assert.match(mod.choiceDetail(state, 'take-server'), /not silently deleted/)
  })
})

test('an unknown or third choice is rejected — no automatic merge is renderable', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    // The reducer only ever accepts choices from CONFLICT_CHOICES.
    for (const bogus of ['auto-merge', 'three-way', 'server-wins']) {
      assert.equal(mod.CONFLICT_CHOICES.includes(bogus), false)
      assert.equal(mod.canChoose(state, bogus), false)
    }
  })
})

test('a failed application returns to the SAME two choices with the error surfaced', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    const applying = mod.reduceConflict(state, { type: 'choose', choice: 'take-server' })
    const failed = mod.reduceConflict(applying, { type: 'failed', message: 'network dropped' })
    assert.equal(failed.phase, 'failed')
    assert.equal(failed.error, 'network dropped')
    assert.equal(failed.serverRevision, 14, 'server state unchanged by the failed attempt')
    // Both choices remain offered after a failure.
    assert.equal(mod.canChoose(failed, 'take-server'), true)
    assert.equal(mod.canChoose(failed, 'overwrite-mine'), true)
    const retry = mod.reduceConflict(failed, { type: 'choose', choice: 'overwrite-mine' })
    assert.equal(retry.phase, 'applying')
    assert.equal(retry.choice, 'overwrite-mine')
    assert.equal(retry.error, null)
  })
})

test('phase guards: choose outside detected/failed and dismiss outside resolved are no-ops', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    assert.equal(mod.reduceConflict(state, { type: 'dismissed' }), state)
    const resolved = mod.reduceConflict(
      mod.reduceConflict(state, { type: 'choose', choice: 'take-server' }),
      { type: 'applied', revision: 14 },
    )
    assert.equal(mod.reduceConflict(resolved, { type: 'choose', choice: 'overwrite-mine' }), resolved)
    assert.equal(mod.reduceConflict(resolved, { type: 'applied', revision: 16 }), resolved)
  })
})
