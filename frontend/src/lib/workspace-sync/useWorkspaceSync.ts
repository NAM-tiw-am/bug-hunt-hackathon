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
import type { AutosaveSnapshot, ChangeAttempt, ChangeReceipt, FileMap, SendOutcome, ServerDocument } from './autosave'
import {
  ACKED_KEY,
  RECEIPTS_KEY,
  SYNC_STATUS_KEY,
  createIdbSyncKV,
  makeHistoryEntry,
  planReplay,
  recordReceipt,
} from './pending-store'
import type { StoredAckedSnapshot, StoredPendingChange, StoredSyncStatus, SyncKV } from './pending-store'
import { classifyChangeError, fetchWorkspaceDocument, patchWorkspaceChanges } from '../workspace-api'

const PENDING_PREFIX = 'pending:'
const HISTORY_PREFIX = 'history:'

/**
 * Pure reconcile gate (6.3 step 9 / 6.4): adopt the server document only when
 * it advances the local revision AND nothing is in flight or queued. An
 * adoption racing an in-flight PATCH would guarantee a REVISION_CONFLICT, and
 * reconcile runs again on the next notification, poll tick or reconnect.
 */
export function canAdoptServerDocument(
  docRevision: number,
  baseRevision: number,
  state: { phase: string; attemptInFlight: unknown; unsentCount: number },
): boolean {
  if (docRevision <= baseRevision) return false
  if (state.phase === 'conflict' || state.phase === 'frozen') return false
  if (state.attemptInFlight !== null) return false
  return state.unsentCount === 0
}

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
  /** Lease re-authorization arrived: flush a parked re-authorization attempt. */
  resumeParked: () => void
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
  /** In-memory mirror of the bounded durable receipt log. */
  const receiptsRef = useRef<ChangeReceipt[]>([])

  const onAdoptRef = useRef(options.onAdoptServerFiles)
  onAdoptRef.current = options.onAdoptServerFiles

  /* ---------- engine lifecycle ---------- */

  useEffect(() => {
    if (!enabled || !workspaceId) {
      engineRef.current = null
      setSnapshot(null)
      return
    }
    receiptsRef.current = []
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
          const status: StoredSyncStatus = {
            workspace_id: workspaceId,
            lastReceipt: persist.receipt,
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
        // Bounded receipt log: append the fresh receipt, prune everything the
        // acked snapshot already covers, cap the log. Receipts exist so a
        // reload can tell server-saved from local-only work; they must never
        // grow unboundedly during a long session.
        if (persist.receipt || persist.acked) {
          const acked: StoredAckedSnapshot | null = persist.acked
            ? {
                workspace_id: workspaceId,
                revision: persist.acked.revision,
                state_hash: persist.acked.state_hash,
                files: persist.acked.files,
                saved_at_ms: persist.acked.saved_at_ms,
              }
            : null
          receiptsRef.current = recordReceipt(receiptsRef.current, persist.receipt ?? null, acked)
          void kv.put(RECEIPTS_KEY, receiptsRef.current).catch(() => undefined)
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
          // Reconnect replay (6.4): planReplay refreshes base_revision from
          // the server's CURRENT document when reachable (the client never
          // assumes its local state is current) and orders the stored changes;
          // the engine seals every replayed id so the ORIGINAL bytes are kept
          // and concurrent edits mint new change ids behind the replay.
          let serverDocument: ServerDocument | null = null
          try {
            const doc = await fetchWorkspaceDocument(workspaceId)
            serverDocument = {
              workspace_id: doc.workspace_id,
              revision: doc.revision,
              state_hash: doc.state_hash,
              files: doc.files as FileMap,
            }
          } catch {
            // Server unreachable: replay still runs on the local base revision.
          }
          const plan = planReplay(
            [stored],
            serverDocument ?? {
              workspace_id: workspaceId,
              revision: baseRevisionRef.current,
              state_hash: stateHashRef.current ?? '',
              files: {},
            },
          )
          engine.enqueueReplay(plan)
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
      // Adopt only when the document advances the local revision AND nothing
      // is in flight or queued: an adoption racing an in-flight PATCH would
      // guarantee a REVISION_CONFLICT. Skipped reconciles re-run on the next
      // notification, poll tick or reconnect.
      const snap = engine.snapshot()
      if (!canAdoptServerDocument(doc.revision, baseRevisionRef.current, snap)) return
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

  const resumeParked = useCallback((): void => {
    engineRef.current?.resumeParked()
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
    resumeParked,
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
