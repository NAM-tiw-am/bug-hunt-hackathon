// Durable workspace-sync storage (v3.6 section 6.4): pending changes, known
// receipts, the last acknowledged snapshot, sync status, and append-only
// local history (conflict losers, pre-freeze queues).
//
// Two layers so tests stay pure:
//   - SyncKV: a minimal async key/value store interface. MemorySyncKV is the
//     test/SSR implementation; IdbSyncKV is the plain IndexedDB binding
//     (no external dependency, same idb-style code as ../persistence.ts).
//   - Pure queue helpers (planReplay, pruneAcked) that operate on records.

import type { ChangeReceipt, FileMap, ServerDocument } from './autosave'

export interface StoredPendingChange {
  client_change_id: string
  files: FileMap
  /** Revision the change was queued against (refreshed on replay). */
  base_revision_at_queue: number
  queued_at_ms: number
  attempts: number
}

export interface StoredAckedSnapshot {
  workspace_id: string
  revision: number
  state_hash: string | null
  files: FileMap
  saved_at_ms: number
}

export interface StoredHistoryEntry {
  /** Monotonic id (timestamp + counter) so entries never overwrite. */
  id: string
  kind: 'conflict-loser' | 'pre-freeze' | 'overwritten'
  files: FileMap
  revision_hint: number | null
  saved_at_ms: number
}

export interface StoredSyncStatus {
  workspace_id: string
  lastReceipt: ChangeReceipt | null
  lastError: string | null
  updatedAtMs: number
}

export const SYNC_STATUS_KEY = 'sync-status'
export const ACKED_KEY = 'acked-snapshot'
/** Single bounded key holding the pruned receipt log (never per-receipt keys). */
export const RECEIPTS_KEY = 'receipts'

export interface SyncKV {
  get<T>(key: string): Promise<T | null>
  put<T>(key: string, value: T): Promise<void>
  delete(key: string): Promise<void>
  getAll<T>(): Promise<T[]>
}

/* ---------- memory implementation (tests / SSR / private-mode fallback) ---------- */

export class MemorySyncKV implements SyncKV {
  private map = new Map<string, unknown>()

  async get<T>(key: string): Promise<T | null> {
    const value = this.map.get(key)
    return value === undefined ? null : (value as T)
  }

  async put<T>(key: string, value: T): Promise<void> {
    this.map.set(key, value)
  }

  async delete(key: string): Promise<void> {
    this.map.delete(key)
  }

  async getAll<T>(): Promise<T[]> {
    return Array.from(this.map.values()) as T[]
  }
}

/* ---------- IndexedDB implementation ---------- */

const SYNC_DB_NAME = 'bhctf-ws-sync'
const SYNC_DB_VERSION = 1
const SYNC_STORE = 'sync'

export function createIdbSyncKV(): SyncKV {
  if (typeof indexedDB === 'undefined') {
    // SSR or hardened browser: fall back to memory so editing still works,
    // honestly labeled local-only by the status layer.
    return new MemorySyncKV()
  }
  let dbPromise: Promise<IDBDatabase> | null = null
  const open = (): Promise<IDBDatabase> => {
    if (!dbPromise) {
      dbPromise = new Promise((resolve, reject) => {
        const req = indexedDB.open(SYNC_DB_NAME, SYNC_DB_VERSION)
        req.onupgradeneeded = () => {
          const db = req.result
          if (!db.objectStoreNames.contains(SYNC_STORE)) {
            db.createObjectStore(SYNC_STORE)
          }
        }
        req.onsuccess = () => {
          req.result.onversionchange = () => {
            req.result.close()
            dbPromise = null
          }
          resolve(req.result)
        }
        req.onerror = () => {
          dbPromise = null
          reject(req.error ?? new Error('Failed to open workspace sync database'))
        }
      })
    }
    return dbPromise
  }
  const tx = async <T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> => {
    const db = await open()
    return new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(SYNC_STORE, mode)
      const request = run(transaction.objectStore(SYNC_STORE))
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error ?? new Error('Workspace sync request failed'))
      transaction.onabort = () => reject(transaction.error ?? new Error('Workspace sync transaction aborted'))
    })
  }
  return {
    async get<T>(key: string): Promise<T | null> {
      const value = await tx<T | undefined>('readonly', (store) => store.get(key) as IDBRequest<T | undefined>)
      return value === undefined ? null : value
    },
    async put<T>(key: string, value: T): Promise<void> {
      await tx('readwrite', (store) => store.put(value, key) as IDBRequest<IDBValidKey>)
    },
    async delete(key: string): Promise<void> {
      await tx('readwrite', (store) => store.delete(key) as IDBRequest<undefined>)
    },
    async getAll<T>(): Promise<T[]> {
      const values = await tx<T[]>('readonly', (store) => store.getAll() as IDBRequest<T[]>)
      return values ?? []
    },
  }
}

/* ---------- queue helpers (pure) ---------- */

/**
 * Reconnect replay plan (6.4): pending changes replay under the SAME
 * idempotency keys with base_revision refreshed to the server's current
 * revision. The send loop then advances the base after each receipt, so
 * replays chain correctly without assuming the local state is current.
 * The output feeds AutosaveEngine.enqueueReplay directly: entries carry the
 * original queued_at_ms (order + debounce timing) and the refreshed
 * base_revision, and every replayed id is SEALED by the engine.
 */
export function planReplay(
  pending: StoredPendingChange[],
  serverDocument: ServerDocument,
): Array<{ client_change_id: string; files: FileMap; queued_at_ms: number; base_revision: number; attempts: number }> {
  return pending
    .slice()
    .sort((a, b) => a.queued_at_ms - b.queued_at_ms)
    .map((entry) => ({
      client_change_id: entry.client_change_id,
      files: entry.files,
      queued_at_ms: entry.queued_at_ms,
      base_revision: serverDocument.revision,
      attempts: entry.attempts + 1,
    }))
}

/** Append-only history entry factory: ids never collide, order is stable. */
let historyCounter = 0
export function makeHistoryEntry(
  kind: StoredHistoryEntry['kind'],
  files: FileMap,
  revisionHint: number | null,
  nowMs: number,
): StoredHistoryEntry {
  historyCounter += 1
  return {
    id: `${nowMs.toString(36)}-${historyCounter.toString(36)}`,
    kind,
    files,
    revision_hint: revisionHint,
    saved_at_ms: nowMs,
  }
}

/* ---------- mount consult (MAJOR B) ---------- */

export interface StoredPendingSplit {
  /** Stored pendings WITHOUT a durable receipt: these replay on mount (6.4). */
  replayable: StoredPendingChange[]
  /** Receipts proving the matching stored pendings were acknowledged. */
  acked: ChangeReceipt[]
}

/**
 * Split stored pending changes against the durable receipt consult (MAJOR B):
 * a pending whose client_change_id already has a stored receipt was saved
 * server-side, so replaying it again would only re-fetch the original receipt
 * - and when a teammate (or a second tab) advanced the revision meanwhile,
 * that original receipt would REGRESS the base revision. The consult reads
 * the bounded receipt log plus the last sync-status receipt, because the log
 * is pruned against the acked snapshot and the newest acknowledgment may
 * survive only in the status record.
 */
export function splitStoredPending(
  stored: StoredPendingChange[],
  receipts: ChangeReceipt[],
  lastReceipt: ChangeReceipt | null,
): StoredPendingSplit {
  const known = new Map<string, ChangeReceipt>()
  for (const receipt of receipts) known.set(receipt.client_change_id, receipt)
  if (lastReceipt) known.set(lastReceipt.client_change_id, lastReceipt)
  const replayable: StoredPendingChange[] = []
  const acked: ChangeReceipt[] = []
  for (const entry of stored) {
    const receipt = known.get(entry.client_change_id)
    if (receipt) acked.push(receipt)
    else replayable.push(entry)
  }
  return { replayable, acked }
}

export interface MountRestorePlan {
  /** Replay entries for the engine: only pendings without a durable receipt. */
  replayPlan: ReturnType<typeof planReplay>
  /**
   * Revision floor proved by the receipts of already-acked stored pendings;
   * the mounted base revision must never sit below it.
   */
  ackedRevisionFloor: number
}

/**
 * Mount-time restore decision (MAJOR B + MINOR 7): normalize the stored
 * pending queue (legacy single-record stores included), drop pendings whose
 * receipt is already durable (server-saved work never replays), and plan the
 * 6.4 reconnect replay for the rest with the base refreshed from the server
 * document (or the local fallback when the server is unreachable).
 */
export function planMountRestore(
  stored: StoredPendingChange[] | StoredPendingChange | null,
  receipts: ChangeReceipt[],
  lastReceipt: ChangeReceipt | null,
  serverDocument: ServerDocument | null,
  localFallback: { workspace_id: string; revision: number; state_hash: string | null },
): MountRestorePlan {
  const list = Array.isArray(stored) ? stored : stored ? [stored] : []
  const split = splitStoredPending(list, receipts, lastReceipt)
  const ackedRevisionFloor = split.acked.reduce((max, receipt) => Math.max(max, receipt.revision), 0)
  const base = serverDocument ?? {
    workspace_id: localFallback.workspace_id,
    revision: localFallback.revision,
    state_hash: localFallback.state_hash ?? '',
    files: {},
  }
  return {
    replayPlan: split.replayable.length > 0 ? planReplay(split.replayable, base) : [],
    ackedRevisionFloor,
  }
}

/** Prune receipts that are older than the acked snapshot revision. */
export function pruneAckedReceipts(receipts: ChangeReceipt[], acked: StoredAckedSnapshot): ChangeReceipt[] {
  return receipts.filter((receipt) => receipt.revision > acked.revision)
}

/**
 * Bounded receipt log (wired into the autosave ack path): append the fresh
 * receipt, prune everything the acked snapshot covers, and cap the log so a
 * long session cannot grow it unboundedly. The React binding persists the
 * returned array under the single RECEIPTS_KEY.
 */
export const MAX_DURABLE_RECEIPTS = 50

export function recordReceipt(
  receipts: ChangeReceipt[],
  receipt: ChangeReceipt | null,
  acked: StoredAckedSnapshot | null,
): ChangeReceipt[] {
  let next = receipt ? [...receipts, receipt] : receipts.slice()
  if (acked) next = pruneAckedReceipts(next, acked)
  if (next.length > MAX_DURABLE_RECEIPTS) {
    next = next.slice(next.length - MAX_DURABLE_RECEIPTS)
  }
  return next
}
