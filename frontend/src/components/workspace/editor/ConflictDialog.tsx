// REVISION_CONFLICT dialog (v3.6 section 6.3, step 11).
//
// Presents EXACTLY two explicit choices - "take server" and "overwrite with
// mine" - with no automatic merge and no implicit winner. The choice is a
// deliberate participant action; the losing document is never silently
// deleted (it stays as an append-only prior revision on the server and in
// this browser's local history).

import { useMemo, useReducer } from 'react'
import type { JSX } from 'react'
import {
  CONFLICT_CHOICES,
  choiceDetail,
  choiceLabel,
  conflictDetected,
  reduceConflict,
} from '../../../lib/workspace-sync/conflict'
import type { ConflictChoice, ConflictState } from '../../../lib/workspace-sync/conflict'
import type { FileMap, ServerDocument } from '../../../lib/workspace-sync/autosave'
import { Button } from '../../../ui/components'

export function ConflictDialog(props: {
  /** Server document carried by the REVISION_CONFLICT response. */
  serverDocument: ServerDocument
  /** The local (losing candidate) full document. */
  localFiles: FileMap
  /** Change id whose attempt hit the conflict. */
  failedChangeId: string
  applying: boolean
  onTakeServer: () => void
  onOverwriteWithMine: () => void
  /** Number of documents already archived locally (honest accounting). */
  archivedCount: number
}): JSX.Element {
  const { serverDocument, localFiles, failedChangeId, applying, onTakeServer, onOverwriteWithMine, archivedCount } = props

  // The dialog drives the pure choice state machine so the two-choice guard
  // (exactly these actions, one at a time, apply-then-resolve) is real code,
  // not UI convention.
  const initialState = useMemo<ConflictState>(
    () =>
      conflictDetected({
        serverRevision: serverDocument.revision,
        serverStateHash: serverDocument.state_hash,
        serverFiles: serverDocument.files,
        localFiles,
        failedChangeId,
      }),
    [serverDocument, localFiles, failedChangeId],
  )
  const [state, dispatch] = useReducer(reduceConflict, initialState)

  const choose = (choice: ConflictChoice): void => {
    if (state.phase !== 'detected' && state.phase !== 'failed') return
    dispatch({ type: 'choose', choice })
    if (choice === 'take-server') onTakeServer()
    else onOverwriteWithMine()
  }

  return (
    <div className="banner banner-tone-danger" role="alertdialog" aria-label="Revision conflict">
      <span className="banner-title">Your draft and the server disagree</span>
      <div className="small">
        {`The server is now at revision ${serverDocument.revision}. Your last save was based on an older revision, so nothing was applied automatically. Choose exactly one of the two options below; there is no automatic merge.`}
      </div>
      <div style={{ display: 'grid', gap: 8, marginTop: 8 }}>
        {CONFLICT_CHOICES.map((choice) => (
          <div key={choice} style={{ display: 'grid', gap: 4 }}>
            <Button
              size="sm"
              variant={choice === 'take-server' ? 'primary' : 'ghost'}
              disabled={applying || (state.phase !== 'detected' && state.phase !== 'failed')}
              onClick={() => choose(choice)}
              ariaLabel={choiceLabel(choice)}
            >
              {choice === 'take-server'
                ? 'Take server version'
                : 'Overwrite with mine'}
            </Button>
            <span className="small muted">{choiceDetail(state, choice)}</span>
          </div>
        ))}
      </div>
      <div className="small muted" style={{ marginTop: 8 }}>
        {archivedCount > 0
          ? `${archivedCount} earlier document${archivedCount === 1 ? '' : 's'} from this session ${archivedCount === 1 ? 'is' : 'are'} kept in this browser's history - nothing is silently deleted.`
          : 'The losing document is kept in this browser history and on the server as an append-only prior revision - nothing is silently deleted.'}
      </div>
    </div>
  )
}
