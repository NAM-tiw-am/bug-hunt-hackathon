// Level-aware clipboard and text-drop policy (v3.6 spec section 10.1.1).
//
// Rules encoded here (all derived from SERVER-owned level state, never from
// client-local state):
//   - Level 3 permits normal copy/cut/paste and text drop.
//   - Levels 1 and 2 are read-only AND still suppress standard clipboard
//     interactions; line selection remains available for bug reports.
//   - Level 4 remains editable but suppresses copy/cut/paste and text drop;
//     it does not gain Level 3's clipboard permission when initialized from
//     the frozen Level 3 tree.
//   - The policy is re-checked on level/lease changes; a stale client cannot
//     enable clipboard by changing local state (recheckClipboardPolicy always
//     recomputes from the server level, and can only keep or tighten).
//   - This is a deterrent, not a security boundary; the participant-facing
//     disclosure (CLIPBOARD_DISCLOSURE) says so honestly.

export type WorkspaceLevel = 1 | 2 | 3 | 4

/** The four interactions the policy governs. */
export type ClipboardAction = 'copy' | 'cut' | 'paste' | 'drop'

export interface ClipboardPolicy {
  /** Server-owned level the policy was resolved from. */
  level: WorkspaceLevel
  /** True for read-only editor levels (1 and 2). */
  readOnly: boolean
  copy: boolean
  cut: boolean
  paste: boolean
  /** Text drop / drag-insertion of external text. */
  drop: boolean
  /** Suppress the in-editor context menu (its items are clipboard actions). */
  suppressContextMenu: boolean
}

export interface LeaseSnapshot {
  /** Server lease epoch; a mismatched epoch invalidates the lease. */
  write_epoch?: number | null
  auth_version?: number | string | null
  /** ISO deadline of the write lease. */
  expires_at?: string | null
}

/** DOM + keyboard events intercepted in blocked levels (section 10.1.1). */
export const CLIPBOARD_DOM_EVENTS = ['copy', 'cut', 'paste', 'drop', 'dragenter', 'dragover'] as const

/** The container context menu is suppressed separately (its items are clipboard actions). */
export const CONTEXT_MENU_EVENT = 'contextmenu' as const

/** Keymap bindings suppressed in blocked levels (Mod = Ctrl/Cmd per CodeMirror). */
export const CLIPBOARD_KEYMAP_BINDINGS = ['Mod-c', 'Mod-x', 'Mod-v'] as const

/** Honest deterrent disclosure shown with the policy UI. */
export const CLIPBOARD_DISCLOSURE =
  'Clipboard controls are a deterrence policy, not a security boundary. ' +
  'OS clipboard shortcuts, screenshots, OCR, browser developer tools, assistive ' +
  'technology, another device, and manual retyping remain possible.'

export function isWorkspaceLevel(value: number): value is WorkspaceLevel {
  return value === 1 || value === 2 || value === 3 || value === 4
}

/**
 * The MOST restrictive policy, used until the server-owned level arrives
 * (the route level is client-controlled and must never widen the policy).
 * Everything is blocked and the editor is read-only; the first server
 * workspace response replaces it with resolveClipboardPolicy(server level).
 */
export function restrictiveClipboardPolicy(): ClipboardPolicy {
  return {
    level: 1,
    readOnly: true,
    copy: false,
    cut: false,
    paste: false,
    drop: false,
    suppressContextMenu: true,
  }
}

/**
 * Resolve the policy from server-owned level state. This is the ONLY policy
 * producer; callers must not branch on client state before calling it, and
 * callers that render before the server payload exists must hold
 * restrictiveClipboardPolicy() instead of resolving from a route parameter.
 */
export function resolveClipboardPolicy(serverLevel: number): ClipboardPolicy {
  if (serverLevel === 3) {
    return {
      level: 3,
      readOnly: false,
      copy: true,
      cut: true,
      paste: true,
      drop: true,
      suppressContextMenu: false,
    }
  }
  // Levels 1/2: read-only editor, clipboard still suppressed, selection kept.
  // Level 4: editable, clipboard suppressed exactly like 1/2.
  return {
    level: isWorkspaceLevel(serverLevel) ? serverLevel : 1,
    readOnly: serverLevel !== 4,
    copy: false,
    cut: false,
    paste: false,
    drop: false,
    suppressContextMenu: true,
  }
}

export type PolicyDecision = 'allowed' | 'blocked-readonly-level' | 'blocked-level-policy'

/** Why one interaction is (dis)allowed; drives tests and aria/hint text. */
export function policyDecision(policy: ClipboardPolicy, action: ClipboardAction): PolicyDecision {
  const allowed = policy[action]
  if (allowed) return 'allowed'
  if (policy.readOnly) return 'blocked-readonly-level'
  return 'blocked-level-policy'
}

/**
 * Re-check triggered on level/lease changes. The outcome derives ONLY from
 * the server level; a client that mutates its local level state can never
 * widen the policy. Returns the recomputed policy plus whether it changed.
 */
export function recheckClipboardPolicy(
  current: ClipboardPolicy,
  serverLevel: number,
): { policy: ClipboardPolicy; changed: boolean } {
  const next = resolveClipboardPolicy(serverLevel)
  return { policy: next, changed: next.level !== current.level }
}

/**
 * The DOM events a container must attach for this policy: the section 10.1.1
 * clipboard/drop classes in blocked levels, plus the context menu whenever the
 * policy suppresses it (non-CodeMirror surfaces have no CodeMirror extension
 * to do it for them). Level 3 with a non-suppressed menu attaches nothing.
 */
export function policyDomEvents(policy: ClipboardPolicy): string[] {
  const events: string[] = policy.level === 3 ? [] : [...CLIPBOARD_DOM_EVENTS]
  if (policy.suppressContextMenu && !events.includes(CONTEXT_MENU_EVENT)) {
    events.push(CONTEXT_MENU_EVENT)
  }
  return events
}

/**
 * Identity of the lease/freeze state a policy re-check must observe (v3.6
 * 10.1.1: "re-checked on level/lease changes"). A fresh lease record (issue,
 * renewal, revocation - auth_version and write_epoch ride it), a freeze flip
 * or a new workspace descriptor produces a different key; the UI re-runs
 * recheckClipboardPolicy whenever this key changes, without a reload.
 */
export function policyRecheckTriggers(lease: LeaseSnapshot | null | undefined, frozen: boolean): string {
  const auth = lease?.auth_version ?? 'none'
  const epoch = lease?.write_epoch ?? 'none'
  return `${auth}/${epoch}/${frozen ? 'frozen' : 'open'}`
}

/** True when the lease snapshot is usable for writes at `nowMs`. */
export function isLeaseUsable(lease: LeaseSnapshot | null | undefined, nowMs: number): boolean {
  if (!lease) return false
  if (typeof lease.write_epoch !== 'number' || lease.write_epoch < 1) return false
  if (!lease.expires_at) return false
  const expires = Date.parse(lease.expires_at)
  if (Number.isNaN(expires)) return false
  return expires > nowMs
}

/**
 * Lease re-check used on lease changes: the policy itself never widens from
 * a lease, but an expired lease on an editable level must at least stop the
 * participant from assuming writes will be accepted (used by the status UI).
 */
export function leaseRecheckOutcome(
  lease: LeaseSnapshot | null | undefined,
  nowMs: number,
): 'lease-valid' | 'lease-expired' | 'lease-unknown' {
  if (!lease || lease.expires_at === undefined || lease.expires_at === null) return 'lease-unknown'
  return isLeaseUsable(lease, nowMs) ? 'lease-valid' : 'lease-expired'
}

/** Short participant-facing label for a blocked action. */
export function blockedActionLabel(action: ClipboardAction, policy: ClipboardPolicy): string {
  const decision = policyDecision(policy, action)
  if (decision === 'blocked-readonly-level') {
    return `Copy, cut and paste are disabled in read-only level ${policy.level}; line selection stays available for bug reports.`
  }
  return `${action.charAt(0).toUpperCase()}${action.slice(1)} is disabled by the level ${policy.level} policy. ${CLIPBOARD_DISCLOSURE}`
}
