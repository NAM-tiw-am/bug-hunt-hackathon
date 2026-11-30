// REVISION_CONFLICT choice state machine (v3.6 section 6.3, step 11).
//
// On REVISION_CONFLICT the client fetches the server full document and
// presents EXACTLY two explicit choices — "take server" (discard the local
// draft and adopt the server revision) or "overwrite with mine" (submit the
// local full document as a new revision against the current base_revision).
// There is no automatic line-level merge and no implicit winner: the choice
// is a deliberate participant action, and the losing document is NOT silently
// deleted — it is archived as an append-only prior revision (local history
// store, and on the server it remains a prior revision).

export type ConflictChoice = 'take-server' | 'overwrite-mine'

/** The protocol allows exactly these two choices; nothing else is renderable. */
export const CONFLICT_CHOICES: readonly ConflictChoice[] = ['take-server', 'overwrite-mine'] as const

export type ConflictPhase =
  | 'none'
  | 'detected' // conflict surfaced, waiting for a deliberate choice
  | 'applying' // choice made, transport applying it
  | 'resolved' // local state now matches the chosen side
  | 'failed' // the chosen action failed; the same two choices remain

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
  /** Revision the client builds on after resolution (server revision, or the new revision after a successful overwrite). */
  resolvedRevision: number | null
  error: string | null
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
    resolvedRevision: null,
    error: null,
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
    resolvedRevision: null,
    error: null,
  }
}

export type ConflictAction =
  | { type: 'choose'; choice: ConflictChoice }
  | { type: 'applied'; revision: number }
  | { type: 'failed'; message: string }
  | { type: 'dismissed' } // only valid after 'resolved'

/** Pure reducer; the dialog and the autosave engine both drive it. */
export function reduceConflict(state: ConflictState, action: ConflictAction): ConflictState {
  switch (action.type) {
    case 'choose': {
      if (state.phase !== 'detected' && state.phase !== 'failed') return state
      if (!CONFLICT_CHOICES.includes(action.choice)) return state
      return { ...state, phase: 'applying', choice: action.choice, error: null }
    }
    case 'applied': {
      if (state.phase !== 'applying' || !state.choice) return state
      return { ...state, phase: 'resolved', resolvedRevision: action.revision }
    }
    case 'failed': {
      if (state.phase !== 'applying') return state
      // Back to exactly the same two choices; nothing was silently merged.
      return { ...state, phase: 'failed', error: action.message }
    }
    case 'dismissed': {
      if (state.phase !== 'resolved') return state
      return idleConflict()
    }
    default:
      return state
  }
}

/** Guard: is a given choice actually offered right now? */
export function canChoose(state: ConflictState, choice: ConflictChoice): boolean {
  return (state.phase === 'detected' || state.phase === 'failed') && CONFLICT_CHOICES.includes(choice)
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
