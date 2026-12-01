// REVISION_CONFLICT choice state machine (v3.6 section 6.3, step 11).
//
// On REVISION_CONFLICT the client fetches the server full document and
// presents EXACTLY two explicit choices: "take server" (discard the local
// draft and adopt the server revision) or "overwrite with mine" (submit the
// local full document as a new revision against the current base_revision).
// There is no automatic line-level merge and no implicit winner: the choice
// is a deliberate participant action, and the losing document is NOT silently
// deleted; it is archived as an append-only prior revision (local history
// store, and on the server it remains a prior revision).
//
// Phase model (what the dialog can actually reach): the choice is applied
// synchronously by the autosave engine, so the dialog lives in 'detected'
// until a choice is made, flips to 'applying' for the apply call, and then
// unmounts (a fresh conflict remounts the dialog in 'detected' with the new
// server document). There are no resolved/failed/dismissed phases: nothing
// in the UI can reach them, so this machine does not pretend to.

export type ConflictChoice = 'take-server' | 'overwrite-mine'

/** The protocol allows exactly these two choices; nothing else is renderable. */
export const CONFLICT_CHOICES: readonly ConflictChoice[] = ['take-server', 'overwrite-mine'] as const

export type ConflictPhase =
  | 'none'
  | 'detected' // conflict surfaced, waiting for a deliberate choice
  | 'applying' // choice made, engine applying it (dialog disables the buttons)

export interface ConflictState {
  phase: ConflictPhase
  /** Revision + hash + full files currently held by the server. */
  serverRevision: number
  serverStateHash: string
  serverFiles: Record<string, string>
  /** The local (losing or winning-candidate) full document. */
  localFiles: Record<string, string>
  /** The change id whose attempt hit REVISION_CONFLICT. */
  failedChangeId: string
  choice: ConflictChoice | null
}

export function idleConflict(): ConflictState {
  return {
    phase: 'none',
    serverRevision: 0,
    serverStateHash: '',
    serverFiles: {},
    localFiles: {},
    failedChangeId: '',
    choice: null,
  }
}

/** Enter the conflict state after fetching the server full document. */
export function conflictDetected(input: {
  serverRevision: number
  serverStateHash: string
  serverFiles: Record<string, string>
  localFiles: Record<string, string>
  failedChangeId: string
}): ConflictState {
  return {
    phase: 'detected',
    serverRevision: input.serverRevision,
    serverStateHash: input.serverStateHash,
    serverFiles: input.serverFiles,
    localFiles: input.localFiles,
    failedChangeId: input.failedChangeId,
    choice: null,
  }
}

export type ConflictAction = { type: 'choose'; choice: ConflictChoice }

/** Pure reducer; the dialog drives it before handing off to the engine. */
export function reduceConflict(state: ConflictState, action: ConflictAction): ConflictState {
  if (action.type === 'choose') {
    if (state.phase !== 'detected') return state
    if (!CONFLICT_CHOICES.includes(action.choice)) return state
    return { ...state, phase: 'applying', choice: action.choice }
  }
  return state
}

/** Guard: is a given choice actually offered right now? */
export function canChoose(state: ConflictState, choice: ConflictChoice): boolean {
  return state.phase === 'detected' && CONFLICT_CHOICES.includes(choice)
}

/** Participant-facing copy for the two buttons (kept honest and specific). */
export function choiceLabel(choice: ConflictChoice): string {
  return choice === 'take-server' ? 'Take server version' : 'Overwrite with mine'
}

export function choiceDetail(choice: ConflictState, choiceValue: ConflictChoice): string {
  if (choiceValue === 'take-server') {
    return `Adopt the server revision ${choice.serverRevision} as-is. Your draft is kept in this browser's history; it is not silently deleted.`
  }
  return `Submit your full document as a new revision against the server's current revision ${choice.serverRevision}. The server copy stays as an append-only prior revision.`
}
