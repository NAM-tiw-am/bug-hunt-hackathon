// WSS notification hook: one socket per participant (6.6), auto-reconnect
// with jittered backoff, polling fallback when the socket keeps failing.
// Frames are parsed strictly and NEVER trusted as content: every accepted
// frame just triggers a snapshot fetch through onNotification.
//
// Socket lifecycle: the effect re-runs ONLY when the lifecycle key changes
// (enabled, workspaceId, lease token). Callback, socketFactory and `now`
// identities are read through latest-value refs, so a parent re-render never
// tears down a healthy socket (the old per-render default `now` did exactly
// that: a fresh closure in the dep array recreated the WebSocket every render).

import { useEffect, useRef } from 'react'
import {
  nextBackoffMs,
  nextTransportState,
  parseNotificationFrame,
  pollDue,
  frameRequiresFetch,
  WS_FALLBACK_AFTER_FAILURES,
  WS_POLL_INTERVAL_MS,
  workspaceNotificationWsUrl,
} from './notifications'
import type { NotificationFrame, WsTransportState } from './notifications'

export type WsMessageEvent = { data: unknown }

export interface WsSocketLike {
  close(): void
  addEventListener(type: 'open' | 'error' | 'close', handler: () => void): void
  addEventListener(type: 'message', handler: (event: WsMessageEvent) => void): void
  removeEventListener(type: 'open' | 'error' | 'close', handler: () => void): void
  removeEventListener(type: 'message', handler: (event: WsMessageEvent) => void): void
}

export type SocketFactory = (url: string) => WsSocketLike

function defaultSocketFactory(url: string): WsSocketLike {
  const socket = new WebSocket(url)
  return {
    close: () => socket.close(),
    addEventListener: (type, handler) => socket.addEventListener(type, handler as EventListener),
    removeEventListener: (type, handler) => socket.removeEventListener(type, handler as EventListener),
  }
}

/** Module-level default (never minted per render; see the lifecycle key). */
const DEFAULT_NOW: () => number = () => Date.now()

/**
 * The ONLY inputs that may tear the socket down: enabled, workspaceId and the
 * lease token (a new lease token must ride a fresh socket: the old socket
 * authenticates with a token the server will close). Everything else flows
 * through refs and must never enter this key.
 */
export function notificationLifecycleKey(
  enabled: boolean,
  workspaceId: string | null,
  leaseToken: string | null,
): string {
  return `${enabled ? '1' : '0'}:${workspaceId ?? ''}:${leaseToken ?? ''}`
}

export interface NotificationControllerOptions {
  origin: string
  workspaceId: string
  /** Resolves the CURRENT lease token at every (re)connect attempt. */
  getLeaseToken?: () => string | null
  /** Current durable revision + hash for the frameRequiresFetch check. */
  getLocalState: () => { revision: number; stateHash: string | null }
  /** Called for every frame that requires a snapshot fetch. */
  onNotification: (frame: NotificationFrame) => void
  /** Polling fallback tick; also called once when degrading to polling. */
  onPollTick: () => void
  socketFactory: SocketFactory
  now: () => number
}

/**
 * The full socket lifecycle as a plain factory so tests can drive it without
 * a React renderer: connect, reconnect with jittered backoff, polling
 * fallback, strict frame parsing. stop() is idempotent and final.
 */
export function createNotificationController(options: NotificationControllerOptions): { stop(): void } {
  let socket: WsSocketLike | null = null
  let disposed = false
  let attempt = 0
  let consecutiveFailures = 0
  let transport: WsTransportState = 'connecting'
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let pollTimer: ReturnType<typeof setInterval> | null = null
  let lastPollMs: number | null = null

  const stopPolling = (): void => {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  const startPolling = (): void => {
    if (pollTimer !== null || disposed) return
    transport = nextTransportState(transport, 'poll-start')
    lastPollMs = null
    // The interval only paces; pollDue keeps the real interval cadence.
    pollTimer = setInterval(() => {
      const nowMs = options.now()
      if (!pollDue(nowMs, lastPollMs, WS_POLL_INTERVAL_MS)) return
      lastPollMs = nowMs
      options.onPollTick()
    }, 1000)
    options.onPollTick()
  }

  const scheduleReconnect = (): void => {
    if (disposed) return
    attempt += 1
    consecutiveFailures += 1
    transport = nextTransportState(transport, 'close')
    if (consecutiveFailures >= WS_FALLBACK_AFTER_FAILURES) {
      startPolling()
      // One reconnect attempt stays scheduled while polling so a healthy
      // socket later promotes the transport back off the fallback.
    }
    const delay = nextBackoffMs(attempt, Math.random())
    reconnectTimer = setTimeout(() => void connect(), delay)
  }

  const handleMessage = (event: WsMessageEvent): void => {
    // The parser extracts ONLY the (workspace_id, revision, state_hash)
    // triple; anything else is dropped. Content always comes from fetches.
    const frame = parseNotificationFrame(safeJsonParse(event.data))
    if (!frame) return
    const local = options.getLocalState()
    if (frameRequiresFetch(frame, local.revision, local.stateHash)) {
      options.onNotification(frame)
    }
  }

  const openHandler = (): void => {
    if (disposed) return
    attempt = 0
    consecutiveFailures = 0
    transport = nextTransportState(transport, 'open')
    stopPolling()
  }
  const errorHandler = (): void => {
    transport = nextTransportState(transport, 'error')
  }
  const messageHandler = (event: WsMessageEvent): void => handleMessage(event)
  const closeHandler = (): void => {
    if (disposed) return
    scheduleReconnect()
  }

  const connect = (): void => {
    if (disposed) return
    // Shipped contract (routers/workspace.py): the socket authenticates with
    // the workspace lease; an empty token gets closed by Query(min_length=10)
    // and the client degrades to the bounded poller (honest, never faked).
    const token = options.getLeaseToken?.() ?? ''
    socket = options.socketFactory(workspaceNotificationWsUrl(options.origin, options.workspaceId, token))
    socket.addEventListener('open', openHandler)
    socket.addEventListener('message', messageHandler)
    socket.addEventListener('error', errorHandler)
    socket.addEventListener('close', closeHandler)
  }

  connect()

  return {
    stop(): void {
      if (disposed) return
      disposed = true
      if (reconnectTimer !== null) clearTimeout(reconnectTimer)
      stopPolling()
      if (socket) {
        socket.removeEventListener('open', openHandler)
        socket.removeEventListener('message', messageHandler)
        socket.removeEventListener('error', errorHandler)
        socket.removeEventListener('close', closeHandler)
        socket.close()
      }
      transport = nextTransportState(transport, 'shutdown')
    },
  }
}

export interface UseWorkspaceNotificationsOptions {
  workspaceId: string | null
  /**
   * The CURRENT workspace lease token. A token change tears the socket down
   * and reconnects with the fresh token; an empty/missing token makes the
   * server close the socket and the client degrades to the bounded poller
   * (honest, never faked).
   */
  leaseToken?: string | null
  /** Fallback token source used at every (re)connect when leaseToken is unset. */
  getLeaseToken?: () => string | null
  /** Current durable revision + hash for the frameRequiresFetch check. */
  getLocalState: () => { revision: number; stateHash: string | null }
  /** Called for every frame that requires a snapshot fetch. */
  onNotification: (frame: NotificationFrame) => void
  /** Polling fallback tick; also called once when degrading to polling. */
  onPollTick: () => void
  enabled: boolean
  socketFactory?: SocketFactory
  now?: () => number
}

export function useWorkspaceNotifications(options: UseWorkspaceNotificationsOptions): void {
  // Latest-value refs: the socket lifecycle effect must not restart when the
  // parent re-renders with new closures (including a freshly minted default
  // `now`), only when the lifecycle key itself changes.
  const optionsRef = useRef(options)
  optionsRef.current = options
  const lifecycleKey = notificationLifecycleKey(options.enabled, options.workspaceId, options.leaseToken ?? null)

  useEffect(() => {
    const current = optionsRef.current
    if (!current.enabled || !current.workspaceId) return
    const controller = createNotificationController({
      origin: window.location.origin,
      workspaceId: current.workspaceId,
      getLeaseToken: () => optionsRef.current.leaseToken ?? optionsRef.current.getLeaseToken?.() ?? null,
      getLocalState: () => optionsRef.current.getLocalState(),
      onNotification: (frame) => optionsRef.current.onNotification(frame),
      onPollTick: () => optionsRef.current.onPollTick(),
      socketFactory: (url) => (optionsRef.current.socketFactory ?? defaultSocketFactory)(url),
      now: () => (optionsRef.current.now ?? DEFAULT_NOW)(),
    })
    return () => controller.stop()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lifecycleKey])
}

function safeJsonParse(data: unknown): unknown {
  if (typeof data !== 'string') return null
  try {
    return JSON.parse(data)
  } catch {
    return null
  }
}
