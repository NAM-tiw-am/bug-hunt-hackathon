// Static extension factory for the v3.6 participant editor (v3.6 5.1).
//
// "minimalSetup plus explicit extensions only: line numbers, active line,
// folding, bracket matching, indentation, completion, search, selection
// match, challenge keymaps, and the active language." The language rides a
// compartment in CodeMirrorEditor; the policy, editable and save-keymap
// compartments do too. Everything static lives here so the factory stays a
// pure, testable module: the completion extension is part of the shipped
// factory (asserted in tests/workspace_editor_extensions.test.mjs) and no
// AI/agent behavior ships with it - autocompletion() only exposes the
// language packages' own local completion sources.
//
// The application never invokes clipboard APIs here and never evaluates
// student source: these extensions only shape editor behavior.

import type { Extension } from '@codemirror/state'
import { EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter } from '@codemirror/view'
import { minimalSetup } from 'codemirror'
import { bracketMatching, foldGutter, foldKeymap, indentOnInput, indentUnit } from '@codemirror/language'
import { historyKeymap, indentWithTab, standardKeymap } from '@codemirror/commands'
import { autocompletion, completionKeymap } from '@codemirror/autocomplete'
import { highlightSelectionMatches, searchKeymap } from '@codemirror/search'

/**
 * The static extension list: minimalSetup + the explicit section 5.1 extras.
 * The active language, clipboard policy and editable compartments are layered
 * on top by CodeMirrorEditor (document-scoped, reconfigured at runtime).
 */
export function editorStaticExtensions(fontSize: number): Extension[] {
  return [
    minimalSetup,
    // Explicit extras on top of minimalSetup (history already included).
    lineNumbers(),
    highlightActiveLineGutter(),
    highlightActiveLine(),
    foldGutter(),
    bracketMatching(),
    indentUnit.of('  '),
    indentOnInput(),
    // Section 5.1 "completion": the language packages' own completion sources
    // (local, no network, no AI service). completionKeymap binds the accept /
    // navigation shortcuts consistently with the rest of the keymap stack.
    autocompletion(),
    highlightSelectionMatches(),
    keymap.of([
      ...standardKeymap,
      ...historyKeymap,
      ...searchKeymap,
      ...foldKeymap,
      ...completionKeymap,
      indentWithTab,
    ]),
    EditorView.theme({
      '&': { fontSize: `${fontSize}px` },
      '.cm-scroller': {
        fontFamily: "'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, monospace",
        lineHeight: '1.5',
      },
    }),
  ]
}
