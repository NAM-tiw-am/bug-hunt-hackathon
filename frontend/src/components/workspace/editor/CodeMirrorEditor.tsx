// Small in-repo React lifecycle component around EditorView (v3.6 5.1).
//
// - The view is created in useEffect and destroyed (view.destroy()) on
//   cleanup; document text lives INSIDE CodeMirror, so keystrokes never
//   route through a React rerender. Changes leave through an updateListener
//   subscription (onDocChange) and external content arrives through an
//   explicit adopt mechanism, not through props on every keystroke.
// - Document identity changes (path switch) rebuild a fresh EditorState;
//   smaller reconfigurations (clipboard policy, language) go through
//   compartments.
// - Extensions are minimalSetup plus explicit extras only: line numbers,
//   active line, folding, bracket matching, indentation, history (from
//   minimalSetup), search, highlight-selection-match, challenge keymaps and
//   the active language, loaded by dynamic import from the fixed allowlist.
// - The active clipboard policy is reconfigured on level/lease changes; a
//   stale client cannot enable clipboard by changing local state because the
//   policy always arrives from the server-owned level resolution.

import { useEffect, useRef } from 'react'
import type { JSX } from 'react'
import { Compartment, EditorState, Prec } from '@codemirror/state'
import type { Extension } from '@codemirror/state'
import { EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter } from '@codemirror/view'
import { minimalSetup } from 'codemirror'
import { bracketMatching, foldGutter, foldKeymap, indentOnInput, indentUnit } from '@codemirror/language'
import { historyKeymap, indentWithTab, standardKeymap } from '@codemirror/commands'
import { highlightSelectionMatches, searchKeymap } from '@codemirror/search'
import { clipboardPolicyExtensions } from './clipboard-extensions'
import { languageForPath, loadEditorLanguage } from './language'
import type { ClipboardPolicy } from '../../../lib/workspace-sync/clipboard-policy'
import './editor.css'

export interface CodeMirrorEditorProps {
  /** Normalized path; a change means a new document identity. */
  path: string
  initialContent: string
  /** Resolved from server-owned level state by the parent. */
  policy: ClipboardPolicy
  /** Mod/Ctrl+S hook (challenge keymap). */
  onSave?: () => void
  /** Change subscription; called after doc edits, not on selection moves. */
  onDocChange?: (path: string, doc: string) => void
  /** View ready (created or document swapped); gives imperative access. */
  onDocReady?: (path: string, view: EditorView) => void
  /**
   * Bump to force the editor to adopt `adoptContent` (server document after
   * "take server", frozen Level 3 tree hand-off). Adoption does not emit
   * onDocChange, so it never re-queues the adopted text as a local edit.
   */
  adoptToken: number
  adoptContent: string | null
  fontSize?: number
  /**
   * True while the sync phase forbids edits (conflict dialog open, level
   * frozen): keystrokes are BLOCKED at the editor boundary, not silently
   * dropped after the fact (F19). Driven by the sync phase, never local state.
   */
  readOnly?: boolean
}

interface EditorCompartments {
  policy: Compartment
  language: Compartment
  editable: Compartment
}

/** Facet set that makes the CodeMirror view read-only (blocks keystrokes). */
function editableExtensions(readOnly: boolean): Extension[] {
  return [EditorView.editable.of(!readOnly), EditorState.readOnly.of(readOnly)]
}

export function CodeMirrorEditor(props: CodeMirrorEditorProps): JSX.Element {
  const {
    path,
    initialContent,
    policy,
    onSave,
    onDocChange,
    onDocReady,
    adoptToken,
    adoptContent,
    fontSize = 14,
    readOnly = false,
  } = props

  const hostRef = useRef<HTMLDivElement | null>(null)
  const viewRef = useRef<EditorView | null>(null)
  const compartmentsRef = useRef<EditorCompartments | null>(null)
  const suppressChangeRef = useRef(false)
  const pathRef = useRef(path)
  const mountedRef = useRef(false)

  // Latest-callback refs so the one-time mount effect never goes stale.
  const callbacks = useRef({ onDocChange, onSave, onDocReady })
  callbacks.current = { onDocChange, onSave, onDocReady }

  const initialContentRef = useRef(initialContent)
  initialContentRef.current = initialContent

  const buildExtensions = (): Extension[] => {
    const compartments = compartmentsRef.current ?? (compartmentsRef.current = { policy: new Compartment(), language: new Compartment(), editable: new Compartment() })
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
      highlightSelectionMatches(),
      keymap.of([...standardKeymap, ...historyKeymap, ...searchKeymap, ...foldKeymap, indentWithTab]),
      // Challenge keymap: Mod/Cmd+S saves through the workspace handler.
      Prec.high(
        keymap.of([
          {
            key: 'Mod-s',
            run: () => {
              callbacks.current.onSave?.()
              return true
            },
          },
        ]),
      ),
      compartments.language.of([]),
      compartments.policy.of(clipboardPolicyExtensions(policy)),
      compartments.editable.of(editableExtensions(readOnly)),
      EditorView.updateListener.of((update) => {
        if (!update.docChanged) return
        if (suppressChangeRef.current) {
          suppressChangeRef.current = false
          return
        }
        callbacks.current.onDocChange?.(pathRef.current, update.state.doc.toString())
      }),
      EditorView.theme({
        '&': { fontSize: `${fontSize}px` },
        '.cm-scroller': {
          fontFamily: "'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, monospace",
          lineHeight: '1.5',
        },
      }),
    ]
  }

  /* ---------- lifecycle: create once, destroy on unmount ---------- */

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    let disposed = false
    const state = EditorState.create({ doc: initialContentRef.current, extensions: buildExtensions() })
    const view = new EditorView({ state, parent: host })
    viewRef.current = view
    mountedRef.current = true
    callbacks.current.onDocReady?.(pathRef.current, view)
    // Load the language for the initial document (dynamic import chunk).
    void loadEditorLanguage(languageForPath(pathRef.current)).then((language) => {
      const compartments = compartmentsRef.current
      if (!disposed && compartments && language) {
        view.dispatch({ effects: compartments.language.reconfigure(language) })
      }
    })
    return () => {
      disposed = true
      view.destroy()
      viewRef.current = null
      mountedRef.current = false
      compartmentsRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /* ---------- document identity change: fresh EditorState ---------- */

  useEffect(() => {
    if (!mountedRef.current) return
    const view = viewRef.current
    if (!view) return
    if (pathRef.current === path && view.state.doc.toString() === initialContent) return
    pathRef.current = path
    // Fresh state (and fresh compartments) for a new document identity.
    const compartments = { policy: new Compartment(), language: new Compartment(), editable: new Compartment() }
    compartmentsRef.current = compartments
    const state = EditorState.create({ doc: initialContent, extensions: buildExtensions() })
    view.setState(state)
    callbacks.current.onDocReady?.(path, view)
    let disposed = false
    void loadEditorLanguage(languageForPath(path)).then((language) => {
      if (!disposed && language) {
        view.dispatch({ effects: compartments.language.reconfigure(language) })
      }
    })
    return () => {
      disposed = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, initialContent])

  /* ---------- clipboard policy re-check (level/lease changes) ---------- */

  const prevPolicyRef = useRef(policy)
  useEffect(() => {
    const prev = prevPolicyRef.current
    prevPolicyRef.current = policy
    const view = viewRef.current
    const compartments = compartmentsRef.current
    if (!view || !compartments) return
    if (prev.level === policy.level && prev.readOnly === policy.readOnly) return
    view.dispatch({ effects: compartments.policy.reconfigure(clipboardPolicyExtensions(policy)) })
  }, [policy])

  /* ---------- read-only sync phase reconfiguration (conflict / freeze) ---------- */

  const prevReadOnlyRef = useRef(readOnly)
  useEffect(() => {
    const prev = prevReadOnlyRef.current
    prevReadOnlyRef.current = readOnly
    const view = viewRef.current
    const compartments = compartmentsRef.current
    if (!view || !compartments) return
    if (prev === readOnly) return
    view.dispatch({ effects: compartments.editable.reconfigure(editableExtensions(readOnly)) })
  }, [readOnly])

  /* ---------- external content adoption (server doc / conflict winner) ---------- */

  const adoptContentRef = useRef(adoptContent)
  adoptContentRef.current = adoptContent
  const prevAdoptTokenRef = useRef(adoptToken)
  useEffect(() => {
    if (prevAdoptTokenRef.current === adoptToken) return
    prevAdoptTokenRef.current = adoptToken
    const view = viewRef.current
    const next = adoptContentRef.current
    if (!view || next === null) return
    suppressChangeRef.current = true
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: next } })
    // A second docChanged (e.g. from setState during adoption) must not be
    // swallowed forever; the flag is consumed by the next update only.
  }, [adoptToken])

  return <div className="cme" ref={hostRef} role="group" aria-label={`Editor for ${path}`} />
}
