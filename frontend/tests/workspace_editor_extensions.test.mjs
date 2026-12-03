// Test for the v3.6 5.1 editor factory: the static extension set ships the
// completion extension (autocompletion() + completionKeymap from the pinned
// @codemirror/autocomplete package, wired with the language packages' own
// local completion sources; no AI/agent behavior is introduced). The factory
// is a pure module, so the assertion runs against a headless EditorState - no
// DOM needed.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'
import { EditorState } from '@codemirror/state'
import { completionStatus } from '@codemirror/autocomplete'

test('the editor factory includes the completion extension (v3.6 section 5.1)', async () => {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const ext = await server.ssrLoadModule('/src/components/workspace/editor/extensions.ts')
    const state = EditorState.create({ doc: 'const answer = 42\n', extensions: ext.editorStaticExtensions(14) })
    // completionStatus reads the completion state field: undefined means the
    // completion extension is NOT installed, null means installed and idle.
    assert.equal(completionStatus(state), null, 'autocompletion() must be part of the static factory')
    const bare = EditorState.create({ extensions: [] })
    assert.equal(completionStatus(bare), undefined, 'control: the probe distinguishes a state without completion')
    // The factory stays minimal and static: no view creation happened here
    // (headless), and the extension list is produced identically per call.
    const again = ext.editorStaticExtensions(16)
    assert.deepEqual(again.length, ext.editorStaticExtensions(14).length)
  } finally {
    await server.close()
  }
})
