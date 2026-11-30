// CodeMirror extensions implementing the level clipboard policy (10.1.1).
//
// Blocked levels (1, 2, 4) get DOM handlers that intercept copy, cut, paste,
// drop, dragenter and dragover; keymap overrides suppress the copy/cut/paste
// shortcuts; the editor context menu is suppressed because its items are
// clipboard actions; and the drag/drop guards reject text insertion.
//
// The application NEVER invokes clipboard APIs on the participant's behalf —
// there is no navigator.clipboard.writeText anywhere in this path. Level 3
// simply installs nothing and lets the browser behave normally. Line
// selection, keyboard focus and screen-reader workflows are NOT touched in
// any level: only the clipboard/drop events above are intercepted.

import { Prec, EditorState } from '@codemirror/state'
import type { Extension } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { CLIPBOARD_KEYMAP_BINDINGS } from '../../../lib/workspace-sync/clipboard-policy'
import type { ClipboardPolicy } from '../../../lib/workspace-sync/clipboard-policy'

/**
 * DOM-level clipboard/drop interception for blocked levels. Every handler
 * calls preventDefault() (the actual deterrent) and returns true so
 * CodeMirror skips its own insertion handling.
 */
function blockedClipboardDomHandlers(policy: ClipboardPolicy): Extension {
  const reason =
    policy.readOnly
      ? `Clipboard actions are disabled in read-only level ${policy.level}; line selection remains available.`
      : `Clipboard actions are disabled by the level ${policy.level} policy.`
  return EditorView.domEventHandlers({
    copy: (event) => {
      event.preventDefault()
      return true
    },
    cut: (event) => {
      event.preventDefault()
      return true
    },
    paste: (event) => {
      event.preventDefault()
      return true
    },
    // Drag/drop guards: dragover must NOT signal that a drop is welcome, and
    // a textual drop is rejected as an insertion path.
    dragenter: (event) => {
      event.preventDefault()
      return true
    },
    dragover: (event) => {
      event.preventDefault()
      return true
    },
    drop: (event) => {
      event.preventDefault()
      return true
    },
    // The editor context menu's items are clipboard actions; suppress it in
    // blocked levels (devtools and OS-level paths remain possible and the
    // disclosure says so honestly).
    contextmenu: (event) => {
      event.preventDefault()
      event.stopPropagation()
      return true
    },
    // Read-only levels keep native editing keys disabled by CodeMirror's own
    // readOnly facet; this title hint explains the clipboard policy on hover.
    focus: (_event, view) => {
      if (policy.readOnly) {
        view.contentDOM.setAttribute('title', reason)
      }
      return false
    },
  })
}

/** Keyboard suppression of the standard clipboard shortcuts in blocked levels. */
function blockedClipboardKeymap(): Extension {
  const bindings = CLIPBOARD_KEYMAP_BINDINGS.map((combo) => ({
    key: combo,
    run: () => {
      // preventDefault happens inside CodeMirror when a binding returns true;
      // the native copy/cut/paste action never fires.
      return true
    },
  }))
  // Highest precedence so the override wins over standardKeymap/history.
  return Prec.high(keymap.of(bindings))
}

/** Extensions for the resolved policy; empty for level 3 (normal behavior). */
export function clipboardPolicyExtensions(policy: ClipboardPolicy): Extension[] {
  if (policy.level === 3) {
    // Level 3: normal copy/cut/paste and text drop allowed; nothing installed.
    return []
  }
  const readOnlyFacet = policy.readOnly
    ? [EditorState.readOnly.of(true), EditorView.editable.of(false)]
    : [EditorState.readOnly.of(false), EditorView.editable.of(true)]
  return [blockedClipboardDomHandlers(policy), blockedClipboardKeymap(), ...readOnlyFacet]
}
