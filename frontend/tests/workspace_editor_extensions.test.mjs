// Test for the v3.6 5.1 editor factory: the static extension set ships the
// completion extension (autocompletion() + completionKeymap from the pinned
// @codemirror/autocomplete package, wired with the language packages' own
// local completion sources; no AI/agent behavior is introduced). The factory
// is a pure module, so the assertions run against a headless EditorState - no
// DOM needed.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'
import { EditorState } from '@codemirror/state'
import { completionStatus, startCompletion } from '@codemirror/autocomplete'

test('the editor factory includes the completion extension (v3.6 section 5.1)', async () => {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const ext = await server.ssrLoadModule('/src/components/workspace/editor/extensions.ts')
    const state = EditorState.create({ doc: 'const answer = 42\n', extensions: ext.editorStaticExtensions(14) })
    // completionStatus is null whenever no completion is active. In
    // @codemirror/autocomplete 6.20.4 that holds for an idle state AND for a
    // state without the completion state field (it reads
    // state.field(completionState, false) and maps both cases to null), so
    // null is the truthful value here but cannot by itself distinguish an
    // installed extension from an absent one.
    assert.equal(completionStatus(state), null, 'the factory state reports an idle completion status (null)')
    // Distinguishing proof that the factory actually INSTALLED autocompletion:
    // the exported startCompletion() command returns true and dispatches only
    // when the completion state field is present. A minimal fake view is
    // enough because the command only reads view.state and calls
    // view.dispatch - no DOM involved.
    let dispatched = false
    assert.equal(
      startCompletion({ state, dispatch: () => { dispatched = true } }),
      true,
      'startCompletion sees the completion state field: autocompletion() is part of the static factory',
    )
    assert.equal(dispatched, true, 'the completion activation dispatched an effect')
    const bare = EditorState.create({ extensions: [] })
    let bareDispatched = false
    assert.equal(
      startCompletion({ state: bare, dispatch: () => { bareDispatched = true } }),
      false,
      'control: without the completion extension startCompletion is a no-op',
    )
    assert.equal(bareDispatched, false, 'control: no completion effect was dispatched for the bare state')
    assert.equal(completionStatus(bare), null, 'truthful control: completionStatus maps the field-absent state to null too')
    // The factory stays minimal and static: no view creation happened here
    // (headless), and the extension list is produced identically per call.
    const again = ext.editorStaticExtensions(16)
    assert.deepEqual(again.length, ext.editorStaticExtensions(14).length)
  } finally {
    await server.close()
  }
})
