// Composition root for the v3.6 participant editor (component 3).
//
// Binds the CodeMirror lifecycle component, the autosave engine + durable
// store, the WSS notification client, the level clipboard policy, the
// conflict dialog, the sync/deadline status bar and the bounded command
// panel into one surface. Every UI element reads real state: the policy is
// resolved from the SERVER-owned level (re-checked on level/lease changes),
// the sync chips come from the engine snapshot, and the command selector is
// populated only from the server allowlist.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { JSX } from 'react'
import { CodeMirrorEditor } from './CodeMirrorEditor'
import { SyncStatusBar } from './SyncStatusBar'
import { ConflictDialog } from './ConflictDialog'
import { ClipboardDisclosure } from './ClipboardDisclosure'
import { CommandPanel } from './CommandPanel'
import { deserializeAdoption } from '../../../lib/workspace-sync/useWorkspaceSync'
import { useWorkspaceSync } from '../../../lib/workspace-sync/useWorkspaceSync'
import type { WorkspaceSyncApi } from '../../../lib/workspace-sync/useWorkspaceSync'
import { useWorkspaceNotifications } from '../../../lib/workspace-sync/useWorkspaceNotifications'
import {
  policyRecheckTriggers,
  recheckClipboardPolicy,
  resolveClipboardPolicy,
} from '../../../lib/workspace-sync/clipboard-policy'
import type { FileMap } from '../../../lib/workspace-sync/autosave'
import type { LeaseSnapshot } from '../../../lib/workspace-sync/clipboard-policy'
import type { WorkspaceCommandSpec } from '../../../lib/workspace-api'
import { getActiveWorkspaceLease } from '../../../lib/workspace-api'
import { EmptyState, useNowTick } from '../../../ui/components'

export interface WorkspaceEditorProps {
  /** SERVER-owned level (workspace response), never a route-local value. */
  serverLevel: number
  workspaceId: string | null
  revision: number | null
  stateHash: string | null
  /** The active file's content as the page last served it. */
  activePath: string | null
  activeContent: string
  /** Full file map known to the client (loaded files + local edits). */
  fileMap: FileMap
  lease: LeaseSnapshot | null
  /** The CURRENT workspace lease token; a change reconnects the notify socket. */
  leaseToken?: string | null
  deadlineMs: number | null
  frozen: boolean
  allowedCommands: WorkspaceCommandSpec[] | null
  /** Challenge version the execution allowlist + practice dispatch key to. */
  challengeVersionId?: string | null
  /** Page sink for every doc edit (diff/submit flow keeps working). */
  onDocChange: (path: string, content: string) => void
  /** Mod/Cmd+S and "Save now" hook. */
  onSave: () => void
  /** Hydrate the page after the server document is adopted. */
  onAdoptServerFiles: (files: FileMap) => void
  /** F-G-06/07: deadline poll state surfaced by the status bar. */
  deadlineStatus?: { status: 'idle' | 'polling' | 'failed'; attempts: number }
  onRetryDeadline?: () => void
}

export function WorkspaceEditor(props: WorkspaceEditorProps): JSX.Element {
  const {
    serverLevel,
    workspaceId,
    revision,
    stateHash,
    activePath,
    activeContent,
    fileMap,
    lease,
    leaseToken = null,
    deadlineMs,
    frozen,
    allowedCommands,
    challengeVersionId = null,
    onDocChange,
    onSave,
    onAdoptServerFiles,
  } = props

  // Policy: resolved ONLY from the server-owned level, then re-checked through
  // recheckClipboardPolicy on every lease/freeze/focus transition (v3.6 10.1.1:
  // "re-checked on level/lease changes ... a stale client cannot enable
  // clipboard by changing local state"). policyRecheckTriggers keys the re-check
  // to the lease record (issue / renewal / revocation ride auth_version and
  // write_epoch), the frozen flip and window focus regain; the re-check itself
  // derives only from the server level, so it can keep or tighten the outcome
  // and never widen it. The nonce simply forces the re-check to run on those
  // transitions instead of only on level changes.
  const [recheckNonce, setRecheckNonce] = useState(0)
  const recheckKey = `${policyRecheckTriggers(lease, frozen)}#${recheckNonce}`
  useEffect(() => {
    const onFocus = () => setRecheckNonce((n) => n + 1)
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [])
  const policy = useMemo(() => {
    const resolved = resolveClipboardPolicy(serverLevel)
    return recheckClipboardPolicy(resolved, serverLevel).policy
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serverLevel, recheckKey])

  const onAdoptRef = useRef(onAdoptServerFiles)
  onAdoptRef.current = onAdoptServerFiles
  const onDocChangeRef = useRef(onDocChange)
  onDocChangeRef.current = onDocChange

  const fileMapRef = useRef<FileMap>(fileMap)
  useEffect(() => {
    // Merge, not replace: the page may load more files (per-file fetches)
    // while the editor holds newer local edits for the active path.
    fileMapRef.current = { ...fileMap, ...fileMapRef.current }
  }, [fileMap])

  const handleAdopt = useCallback((files: FileMap): void => {
    fileMapRef.current = { ...files }
    onAdoptRef.current(files)
  }, [])

  const sync: WorkspaceSyncApi = useWorkspaceSync({
    workspaceId,
    initialRevision: revision ?? 0,
    initialStateHash: stateHash,
    enabled: workspaceId !== null,
    onAdoptServerFiles: handleAdopt,
  })

  // Freeze hand-off: L4 discards the pre-freeze pending queue (6.4).
  useEffect(() => {
    if (frozen) sync.markFrozen()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [frozen])

  // Lease re-authorization: a freshly issued/renewed lease token flushes an
  // attempt parked on WORKSPACE_LEASE_EXPIRED (same id, original bytes).
  const leaseTokenRef = useRef<string | null>(leaseToken)
  useEffect(() => {
    const previous = leaseTokenRef.current
    leaseTokenRef.current = leaseToken
    if (leaseToken && previous !== leaseToken) sync.resumeParked()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leaseToken])

  // Editor change sink: keep the durable map current and forward to the page.
  const handleDocChange = useCallback(
    (path: string, content: string): void => {
      fileMapRef.current = { ...fileMapRef.current, [path]: content }
      if (workspaceId !== null) sync.storeFileMap(fileMapRef.current)
      onDocChangeRef.current(path, content)
    },
    [workspaceId, sync],
  )

  // WSS notifications: frames are never content; every relevant frame (or a
  // polling tick when the socket is degraded) triggers a server reconcile.
  // The real workspace lease token rides the ?token= query param (the empty
  // token gets the socket closed by the server) and a token change recreates
  // the socket with the fresh lease.
  useWorkspaceNotifications({
    workspaceId,
    enabled: workspaceId !== null,
    leaseToken,
    getLocalState: () => ({
      revision: sync.snapshot?.baseRevision ?? revision ?? 0,
      stateHash,
    }),
    // The shipped socket contract authenticates with the workspace lease:
    // WS /v1/workspaces/{id}/notify?token=<lease token> (routers/workspace.py).
    getLeaseToken: () => getActiveWorkspaceLease(),
    onNotification: () => void sync.reconcileWithServer(),
    onPollTick: () => void sync.reconcileWithServer(),
  })

  const adoptedForPath = useMemo(
    () => deserializeAdoption(sync.adoptedContent, activePath),
    [sync.adoptedContent, activePath],
  )
  const nowMs = useNowTick(15000)

  const lastDurableRevision = sync.snapshot?.lastReceipt?.revision ?? (revision !== null && revision > 0 ? revision : null)

  return (
    <div className="stack" style={{ gap: 10 }}>
      <SyncStatusBar
        snapshot={sync.snapshot}
        deadlineMs={deadlineMs}
        nowMs={nowMs}
        lease={lease}
        level={policy.level}
        frozen={frozen}
        lastDurableRevision={lastDurableRevision}
        deadlineStatus={props.deadlineStatus}
        onRetryDeadline={props.onRetryDeadline}
        onFlushNow={() => {
          sync.flushNow()
          onSave()
        }}
      />

      {sync.snapshot?.conflict && (
        <ConflictDialog
          serverDocument={sync.snapshot.conflict.serverDocument}
          localFiles={sync.snapshot.conflict.localFiles}
          failedChangeId={sync.snapshot.conflict.failedChangeId}
          onTakeServer={sync.takeServer}
          onOverwriteWithMine={sync.overwriteWithMine}
          archivedCount={sync.archivedCount}
        />
      )}

      <ClipboardDisclosure policy={policy} />

      {activePath ? (
      <CodeMirrorEditor
        path={activePath}
        initialContent={activeContent}
        policy={policy}
        readOnly={Boolean(sync.snapshot?.conflict) || frozen}
        onSave={onSave}
        onDocChange={handleDocChange}
        adoptToken={sync.adoptToken}
        adoptContent={adoptedForPath}
      />
    ) : (
      <EmptyState title="No file open" note="Choose a file from the repository tree." />
    )}

    <CommandPanel
      workspaceId={workspaceId}
      levelNo={serverLevel}
      challengeVersionId={challengeVersionId}
      allowedCommands={allowedCommands}
      disabled={false}
    />
    </div>
  )
}
