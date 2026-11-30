// WSS notification hook: one socket per participant (6.6), auto-reconnect
// with jittered backoff, polling fallback when the socket keeps failing.
// Frames are parsed strictly and NEVER trusted as content: every accepted
// frame just triggers a snapshot fetch through onNotification.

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

export interface UseWorkspaceNotificationsOptions {
  workspaceId: string | null
  /** Current durable revision + hash for the frameRequiresFetch check. */
  getLocalState: () => { revision: number; stateHash: string | null }
  /**
   * The CURRENT workspace lease token (shipped contract: the socket
   * authenticates with WS /notify?token=<lease token>). An empty/missing
   * token makes the server close the socket and the client degrades to the
   * bounded poller — honest, never faked.
   */
  getLeaseToken?: () => string | null
  /** Called for every frame that requires a snapshot fetch. */
  onNotification: (frame: NotificationFrame) => void
  /** Polling fallback tick; also called once when degrading to polling. */
  onPollTick: () => void
  enabled: boolean
  socketFactory?: SocketFactory
  now?: () => number
}

export function useWorkspaceNotifications(options: UseWorkspaceNotificationsOptions): void {
  const { workspaceId, enabled, socketFactory } = options
  const now = options.now ?? (() => Date.now())

  // Latest-callback refs: the socket lifecycle effect must not restart when
  // the parent re-renders with new closures.
  const callbacksRef = useRef(options)
  callbacksRef.current = options
  const factoryRef = useRef(socketFactory ?? defaultSocketFactory)

  useEffect(() => {
    if (!enabled || !workspaceId) return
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
        const nowMs = now()
        if (!pollDue(nowMs, lastPollMs, WS_POLL_INTERVAL_MS)) return
        lastPollMs = nowMs
        callbacksRef.current.onPollTick()
      }, 1000)
      callbacksRef.current.onPollTick()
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
      const local = callbacksRef.current.getLocalState()
      if (frameRequiresFetch(frame, local.revision, local.stateHash)) {
        callbacksRef.current.onNotification(frame)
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
      const token = callbacksRef.current.getLeaseToken?.() ?? ''
      socket = factoryRef.current(workspaceNotificationWsUrl(window.location.origin, workspaceId, token))
      socket.addEventListener('open', openHandler)
      socket.addEventListener('message', messageHandler)
      socket.addEventListener('error', errorHandler)
      socket.addEventListener('close', closeHandler)
    }

    connect()

    return () => {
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
    }
  }, [enabled, workspaceId, now])
}

function safeJsonParse(data: unknown): unknown {
  if (typeof data !== 'string') return null
  try {
    return JSON.parse(data)
  } catch {
    return null
  }
}
