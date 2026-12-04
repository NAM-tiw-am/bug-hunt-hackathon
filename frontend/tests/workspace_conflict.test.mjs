// Unit tests for src/lib/workspace-sync/conflict.ts  -  the REVISION_CONFLICT
// choice state machine (6.3 step 11): exactly two explicit choices, no
// automatic merge, deliberate action required, losing document preserved.
// The dialog reaches 'detected' -> 'applying' and then unmounts (the engine
// applies the choice synchronously); there are no resolved/failed/dismissed
// phases because nothing in the UI can reach them.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withConflictModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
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

test('detected -> choose -> applying follows the two-choice protocol, then the dialog unmounts', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    assert.equal(state.phase, 'detected')
    assert.equal(state.choice, null)
    assert.equal(state.failedChangeId, 'id-9')

    const applying = mod.reduceConflict(state, { type: 'choose', choice: 'take-server' })
    assert.equal(applying.phase, 'applying')
    assert.equal(applying.choice, 'take-server')
    // Applying leaves the server state untouched; the engine adopts it.
    assert.equal(applying.serverRevision, 14)
    assert.equal(mod.canChoose(applying, 'take-server'), false, 'no second choice while applying')
  })
})

test('overwrite-with-mine is a first-class choice with its own detail copy', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    const applying = mod.reduceConflict(state, { type: 'choose', choice: 'overwrite-mine' })
    assert.equal(applying.phase, 'applying')
    assert.equal(applying.choice, 'overwrite-mine')
    assert.match(mod.choiceDetail(state, 'overwrite-mine'), /new revision/)
    assert.match(mod.choiceDetail(state, 'take-server'), /not silently deleted/)
  })
})

test('an unknown or third choice is rejected - no automatic merge is renderable', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    // The reducer only ever accepts choices from CONFLICT_CHOICES.
    for (const bogus of ['auto-merge', 'three-way', 'server-wins']) {
      assert.equal(mod.CONFLICT_CHOICES.includes(bogus), false)
      assert.equal(mod.canChoose(state, bogus), false)
      assert.equal(mod.reduceConflict(state, { type: 'choose', choice: bogus }), state)
    }
  })
})

test('phase guards: choosing twice or outside detected is a no-op', async () => {
  await withConflictModule((mod) => {
    const state = detectedState(mod)
    const applying = mod.reduceConflict(state, { type: 'choose', choice: 'take-server' })
    assert.equal(mod.reduceConflict(applying, { type: 'choose', choice: 'overwrite-mine' }), applying)
    const idle = mod.idleConflict()
    assert.equal(mod.reduceConflict(idle, { type: 'choose', choice: 'take-server' }), idle)
  })
})
