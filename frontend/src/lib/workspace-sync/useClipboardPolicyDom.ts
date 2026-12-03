// DOM-level clipboard policy application for non-CodeMirror surfaces (the
// file viewer, terminal toolbar area, and any container that should obey the
// level policy). Blocked levels attach native listeners for copy, cut, paste,
// drop, dragenter and dragover and preventDefault each of them (the in-editor
// context menu is suppressed by the CodeMirror clipboard extension, not
// here); the app itself never invokes clipboard APIs on the participant's
// behalf.
//
// Non-CodeMirror containers suppress their own context menu when the policy
// says so (policyDomEvents): the CodeMirror handler does not exist on these
// surfaces, so without this the right-click clipboard path would stay open.
//
// Selection, focus and screen-reader workflows are untouched: we only stop
// the clipboard/drop event classes named in section 10.1.1.

import { useEffect } from 'react'
import type { RefObject } from 'react'
import { policyDomEvents } from './clipboard-policy'
import type { ClipboardAction, ClipboardPolicy } from './clipboard-policy'

const POLICY_ACTION: Record<string, ClipboardAction> = {
  copy: 'copy',
  cut: 'cut',
  paste: 'paste',
  drop: 'drop',
}

export interface ClipboardPolicyDomOptions {
  policy: ClipboardPolicy
  /** Element whose subtree obeys the policy. */
  container: RefObject<HTMLElement | null>
  /** Optional telemetry-free UI hook (e.g. a toast explaining the block). */
  onBlocked?: (action: ClipboardAction, event: Event) => void
  enabled?: boolean
}

/**
 * Attach the policy listeners while the container exists and the policy is
 * blocking. Level 3 attaches nothing. The event set comes from
 * policyDomEvents(policy): clipboard/drop classes in blocked levels plus the
 * context menu when the policy suppresses it. Re-runs when the policy object
 * identity or the container changes so a level/lease re-check always
 * re-applies the current policy.
 */
export function useClipboardPolicyDom(options: ClipboardPolicyDomOptions): void {
  const { policy, container, onBlocked, enabled = true } = options

  useEffect(() => {
    const element = container.current
    if (!element) return
    if (!enabled) return

    const blocked = new Set<ClipboardAction>(['copy', 'cut', 'paste', 'drop'])
    const blockedEvents = new Set<string>(policyDomEvents(policy))

    const handler = (event: Event): void => {
      const type = event.type
      if (!blockedEvents.has(type)) return
      // dragenter/dragover/contextmenu carry no clipboard action type; they
      // are blocked wholesale so external text and the right-click clipboard
      // menu can never enter the pipeline.
      event.preventDefault()
      if (type in POLICY_ACTION) {
        const action = POLICY_ACTION[type]
        if (blocked.has(action)) onBlocked?.(action, event)
      }
    }

    for (const type of blockedEvents) {
      element.addEventListener(type, handler, { passive: false })
    }
    return () => {
      for (const type of blockedEvents) {
        element.removeEventListener(type, handler)
      }
    }
  }, [policy, container, onBlocked, enabled])
}
