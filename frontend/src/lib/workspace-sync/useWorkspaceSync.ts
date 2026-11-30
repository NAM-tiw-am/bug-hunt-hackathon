// React binding for the autosave engine + durable store (component 3).
//
// Responsibilities:
//   - Own one AutosaveEngine per workspace, feed it the editor's full file
//     map, and expose its snapshot for the status UI.
//   - Persist pending changes / receipts / acked snapshots / history entries
//     to the durable SyncKV (IndexedDB in the browser, memory under SSR).
//   - On mount, load stored pending changes and replay them with refreshed
//     base_revision values under the SAME client_change_id values (6.4).
//   - Bind the online/offline events so the UI can honestly label edits
//     `local only, not server-saved` while the VPS path is unreachable.
//   - Provide takeServer / overwriteWithMine for the conflict dialog and the
//     adoption channel (adoptToken + adoptedContent) for "take server".

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AutosaveEngine } from './autosave'
import type { AutosaveSnapshot, ChangeAttempt, FileMap, SendOutcome } from './autosave'
import {
  ACKED_KEY,
  SYNC_STATUS_KEY,
  createIdbSyncKV,
  makeHistoryEntry,
} from './pending-store'
import type { StoredAckedSnapshot, StoredPendingChange, StoredSyncStatus, SyncKV } from './pending-store'
import { classifyChangeError, fetchWorkspaceDocument, patchWorkspaceChanges } from '../workspace-api'

const PENDING_PREFIX = 'pending:'
const HISTORY_PREFIX = 'history:'
const RECEIPT_PREFIX = 'receipt:'

export interface UseWorkspaceSyncOptions {
  workspaceId: string | null
  /** Revision + hash the page opened with (server snapshot). */
  initialRevision: number
  initialStateHash: string | null
  enabled: boolean
  /** Called when the engine adopts server files ("take server"). */
  onAdoptServerFiles?: (files: FileMap) => void
}

export interface WorkspaceSyncApi {
  snapshot: AutosaveSnapshot | null
  /** Editor change sink: the COMPLETE file map after each edit batch. */
  storeFileMap: (files: FileMap) => void
  flushNow: () => void
  /** Re-fetch the server document and replay pending (reconnect/notify). */
  reconcileWithServer: () => Promise<void>
  takeServer: () => void
  overwriteWithMine: () => void
  /** Level freeze: discard the pre-freeze pending queue (6.4, L4 handoff). */
  markFrozen: () => void
  /** Adoption channel for the editor (bumped when server files arrive). */
  adoptToken: number
  adoptedContent: string | null
  /** Count of archived losing/pre-freeze documents in local history. */
  archivedCount: number
}

export function useWorkspaceSync(options: UseWorkspaceSyncOptions): WorkspaceSyncApi {
  const { workspaceId, initialRevision, initialStateHash, enabled } = options
  const kv = useMemo<SyncKV>(() => createIdbSyncKV(), [])
  const engineRef = useRef<AutosaveEngine | null>(null)
  const [snapshot, setSnapshot] = useState<AutosaveSnapshot | null>(null)
  const [adoptToken, setAdoptToken] = useState(0)
  const [adoptedContent, setAdoptedContent] = useState<string | null>(null)
  const [archivedCount, setArchivedCount] = useState(0)
  const baseRevisionRef = useRef(initialRevision)
  const stateHashRef = useRef<string | null>(initialStateHash)

  const onAdoptRef = useRef(options.onAdoptServerFiles)
  onAdoptRef.current = options.onAdoptServerFiles

  /* ---------- engine lifecycle ---------- */

  useEffect(() => {
    if (!enabled || !workspaceId) {
      engineRef.current = null
      setSnapshot(null)
      return
    }
    const engine = new AutosaveEngine({
      workspaceId,
      initialRevision: Math.max(1, initialRevision),
      onAdoptServerFiles: (files, revision) => {
        baseRevisionRef.current = revision
        setAdoptedContent(serializeForAdoption(files))
        setAdoptToken((token) => token + 1)
        onAdoptRef.current?.(files)
      },
      onArchiveLoser: (entry) => {
        setArchivedCount((count) => count + 1)
        void kv.put(`${HISTORY_PREFIX}${entry.kind}:${entry.atMs}`, makeHistoryEntry(entry.kind, entry.files, null, entry.atMs)).catch(() => undefined)
      },
      onPersist: (persist) => {
        if (persist.pending !== undefined) {
          const pending = persist.pending
          if (pending === null) {
            void kv.delete(PENDING_PREFIX + 'active').catch(() => undefined)
          } else {
            const record: StoredPendingChange = {
              client_change_id: pending.client_change_id,
              files: pending.files,
              base_revision_at_queue: baseRevisionRef.current,
              queued_at_ms: pending.queued_at_ms,
              attempts: 0,
            }
            void kv.put(PENDING_PREFIX + 'active', record).catch(() => undefined)
          }
        }
        if (persist.receipt) {
          const receipt = persist.receipt
          void kv.put(`${RECEIPT_PREFIX}${receipt.client_change_id}`, receipt).catch(() => undefined)
          const status: StoredSyncStatus = {
            workspace_id: workspaceId,
            lastReceipt: receipt,
            lastError: null,
            updatedAtMs: Date.now(),
          }
          void kv.put(SYNC_STATUS_KEY, status).catch(() => undefined)
        }
        if (persist.acked) {
          const acked: StoredAckedSnapshot = {
            workspace_id: workspaceId,
            revision: persist.acked.revision,
            state_hash: persist.acked.state_hash,
            files: persist.acked.files,
            saved_at_ms: persist.acked.saved_at_ms,
          }
          baseRevisionRef.current = persist.acked.revision
          void kv.put(ACKED_KEY, acked).catch(() => undefined)
        }
      },
    })
    engine.setSender(async (attempt: ChangeAttempt): Promise<SendOutcome> => {
      try {
        // Shipped contract (workspace.accept_change): change_bytes is the
        // canonical full-document string, change_hash its SHA-256, and the
        // workspace lease travels in the X-Workspace-Lease header
        // (workspace-api reads the active lease store).
        const receipt = await patchWorkspaceChanges(workspaceId, {
          client_change_id: attempt.client_change_id,
          base_revision: attempt.base_revision,
          change_bytes: attempt.change_bytes,
          change_hash: attempt.change_hash,
          recovery: attempt.recovery,
        })
        return { ok: true, receipt }
      } catch (err) {
        return { ok: false, ...classifyChangeError(err) }
      }
    })
    engineRef.current = engine
    const unsubscribe = engine.subscribe(setSnapshot)

    /* ---------- durable queue replay on mount ---------- */
    void (async () => {
      try {
        const stored = await kv.get<StoredPendingChange>(PENDING_PREFIX + 'active')
        if (stored && engineRef.current === engine) {
          // Reconnect replay: same ids, refreshed base_revision (6.4).
          engine.enqueueReplay([stored])
        }
        const status = await kv.get<StoredSyncStatus>(SYNC_STATUS_KEY)
        if (status?.lastReceipt) {
          baseRevisionRef.current = Math.max(baseRevisionRef.current, status.lastReceipt.revision)
        }
      } catch {
        // Durable store unavailable: editing still works, honestly labeled.
      }
    })()

    /* ---------- online/offline honesty ---------- */
    const handleOnline = (): void => {
      engine.setOnline(true)
      void reconcileRef.current()
    }
    const handleOffline = (): void => engine.setOnline(false)
    if (typeof window !== 'undefined') {
      window.addEventListener('online', handleOnline)
      window.addEventListener('offline', handleOffline)
    }

    return () => {
      unsubscribe()
      engine.destroy()
      if (engineRef.current === engine) engineRef.current = null
      if (typeof window !== 'undefined') {
        window.removeEventListener('online', handleOnline)
        window.removeEventListener('offline', handleOffline)
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, workspaceId, kv])

  /* ---------- server reconciliation (notification / reconnect) ---------- */

  const reconcileRef = useRef<() => Promise<void>>(async () => undefined)
  const reconcileWithServer = useCallback(async (): Promise<void> => {
    const engine = engineRef.current
    if (!engine || !workspaceId) return
    try {
      const doc = await fetchWorkspaceDocument(workspaceId)
      stateHashRef.current = doc.state_hash
      const snap = engine.snapshot()
      if (snap.phase === 'conflict' || snap.phase === 'frozen') return
      if (doc.revision > baseRevisionRef.current) {
        // Newer server content with nothing unsent: adopt it.
        if (engine.snapshot().unsentCount === 0) {
          engine.adoptServerDocument({
            workspace_id: doc.workspace_id,
            revision: doc.revision,
            state_hash: doc.state_hash,
            files: doc.files as FileMap,
          })
          baseRevisionRef.current = doc.revision
          const filesJson = serializeForAdoption(doc.files as FileMap)
          setAdoptedContent(filesJson)
          setAdoptToken((token) => token + 1)
          onAdoptRef.current?.(doc.files as FileMap)
        }
      }
    } catch {
      // Server unreachable: stay in the current (honest) state.
    }
  }, [workspaceId])
  reconcileRef.current = reconcileWithServer

  const storeFileMap = useCallback((files: FileMap): void => {
    engineRef.current?.docChanged(files)
  }, [])

  const flushNow = useCallback((): void => {
    engineRef.current?.flushNow()
  }, [])

  const takeServer = useCallback((): void => {
    engineRef.current?.takeServer()
  }, [])

  const overwriteWithMine = useCallback((): void => {
    engineRef.current?.overwriteWithMine()
  }, [])

  const markFrozen = useCallback((): void => {
    engineRef.current?.discardPendingQueue()
  }, [])

  return {
    snapshot,
    storeFileMap,
    flushNow,
    reconcileWithServer,
    takeServer,
    overwriteWithMine,
    markFrozen,
    adoptToken,
    adoptedContent,
    archivedCount,
  }
}

/**
 * Serialize a file map for the editor adoption channel: the editor shows ONE
 * document at a time, so adoption joins files with markers. The parent picks
 * the active file's content; this helper keeps the exact map.
 */
export function serializeForAdoption(files: FileMap): string {
  return JSON.stringify(files)
}

/** Inverse of serializeForAdoption; returns null on malformed payloads. */
export function deserializeAdoption(json: string | null, activePath: string | null): string | null {
  if (!json) return null
  try {
    const parsed: unknown = JSON.parse(json)
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    const map = parsed as Record<string, unknown>
    if (activePath === null) return null
    const content = map[activePath]
    return typeof content === 'string' ? content : null
  } catch {
    return null
  }
}
