// Fetch wrapper for the Bug Hunt CTF API.
//
// - The access token lives in memory only (module variable). It is obtained at
//   login and on reload via POST /v1/auth/refresh using the HttpOnly,
//   path-scoped refresh cookie (Origin + X-BHCTF-Client headers required).
// - Every request echoes the readable csrf-token cookie as x-csrf-token when
//   present, so the server's double-submit CSRF middleware accepts it.
// - A 401 with code AUTH_TOKEN_EXPIRED triggers one silent refresh and one
//   retry of the original request.
// - Every failure is normalized to ApiRequestError carrying the server error
//   envelope {error:{code,message,request_id,details}}.
//
// REM-023: success envelopes are normalized by unwrap() (bare endpoint
// payloads pass through; a single-key {data: ...} envelope is unwrapped), and
// GET requests honor ETag/If-None-Match: an unchanged 304 answer resolves to
// the last successful payload instead of failing on the empty body.
// REM-033: a successful refresh broadcasts a TOKENLESS signal to other tabs
// over BroadcastChannel; a 401 AUTH_SESSION_REVOKED clears the session,
// notifies subscribers (AuthProvider) and broadcasts the revocation so every
// open tab drops its stale authenticated state. The access token itself is
// never written to storage (audit Bug 2): each tab refreshes its own token
// from the shared HttpOnly refresh cookie.

export class ApiRequestError extends Error {
  code: string
  serverMessage: string
  requestId: string
  details: Record<string, unknown>
  status: number
  network: boolean

  constructor(init: {
    code: string
    serverMessage: string
    requestId?: string
    details?: Record<string, unknown>
    status?: number
    network?: boolean
  }) {
    super(init.serverMessage)
    this.name = 'ApiRequestError'
    this.code = init.code
    this.serverMessage = init.serverMessage
    this.requestId = init.requestId ?? ''
    this.details = init.details ?? {}
    this.status = init.status ?? 0
    this.network = init.network ?? false
  }

  /** Human-facing line: envelope message plus the code for staff-style traces. */
  describe(): string {
    if (this.network) return this.serverMessage
    return this.serverMessage
  }
}

let accessToken: string | null = null

// REM-075: this build's client version, sent as X-Client-Version on every
// /v1 request. The API rejects older clients with 426 CLIENT_VERSION_UNSUPPORTED
// when MINIMUM_CLIENT_VERSION is set, which is the mechanism that forces a
// stale cached SPA to refresh after a contract change. Set VITE_CLIENT_VERSION
// at build time to stamp the release; the default tracks the API major version.
export const CLIENT_VERSION: string =
  (import.meta.env.VITE_CLIENT_VERSION as string | undefined) || '1.0.0'

export function setAccessToken(token: string | null): void {
  accessToken = token
}

export function getAccessToken(): string | null {
  return accessToken
}

interface RefreshResponse {
  access_token: string
  expires_at: string
  server_time: string
}

/* ---------- cross-tab auth broadcast (REM-033) ---------- */

// Tokenless cross-tab signal. The access token is never persisted (audit
// Bug 2): a receiving tab refreshes its own token from the shared HttpOnly
// refresh cookie, and the server's reuse grace lets parallel tabs converge on
// the same successor token.
interface AuthBroadcast {
  t: number
  reason: 'rotated' | 'revoked'
}

const AUTH_CHANNEL_NAME = 'auth:broadcast'

let authChannel: BroadcastChannel | null = null

function getAuthChannel(): BroadcastChannel | null {
  if (typeof window === 'undefined' || typeof BroadcastChannel === 'undefined') return null
  if (!authChannel) {
    try {
      authChannel = new BroadcastChannel(AUTH_CHANNEL_NAME)
    } catch {
      return null
    }
  }
  return authChannel
}

function writeAuthBroadcast(message: AuthBroadcast): void {
  const channel = getAuthChannel()
  if (!channel) return
  try {
    channel.postMessage(message)
  } catch {
    // Coordination degrades to single-tab only; the token still works here.
  }
}

// Set while a refresh is adopted from another tab's broadcast, so adopting a
// rotated token does not re-broadcast and ping-pong between tabs.
let suppressBroadcast = false

/* ---------- session revocation (REM-033) ---------- */

const sessionRevokedListeners = new Set<() => void>()
let sessionRevoked = false

/** True once this session was revoked (401 AUTH_SESSION_REVOKED or a broadcast). */
export function isSessionRevoked(): boolean {
  return sessionRevoked
}

/** Subscribe to session revocation; returns an unsubscribe function. */
export function onSessionRevoked(listener: () => void): () => void {
  sessionRevokedListeners.add(listener)
  return () => {
    sessionRevokedListeners.delete(listener)
  }
}

function isRevocationCode(code: string): boolean {
  return code === 'AUTH_SESSION_REVOKED' || code === 'SESSION_REVOKED'
}

function markSessionRevoked(): void {
  if (sessionRevoked) return
  sessionRevoked = true
  accessToken = null
  // Other tabs learn about the revocation through the broadcast channel.
  writeAuthBroadcast({ t: Date.now(), reason: 'revoked' })
  for (const listener of sessionRevokedListeners) {
    try {
      listener()
    } catch {
      // A broken listener must not break the revocation path for the rest.
    }
  }
}

let refreshInFlight: Promise<boolean> | null = null

/* ---------- CSRF double-submit echo ---------- */

// The server plants a readable `csrf-token` cookie alongside the HttpOnly
// refresh cookie and requires every request to echo that value back in the
// `x-csrf-token` header while the cookie is present (double-submit pattern).
// With no cookie yet (first-visit bootstrap) no header is sent.
function withCsrfHeader(headers: Record<string, string> = {}): Record<string, string> {
  const match =
    typeof document !== 'undefined' && document.cookie.match(/(?:^|;\s*)csrf-token=([^;]+)/)
  return match ? { ...headers, 'x-csrf-token': decodeURIComponent(match[1]) } : headers
}

async function performRefresh(): Promise<boolean> {
  try {
    const res = await fetch('/v1/auth/refresh', {
      method: 'POST',
      credentials: 'include',
      headers: withCsrfHeader({
        Origin: window.location.origin,
        'X-BHCTF-Client': 'web',
        'X-Client-Version': CLIENT_VERSION,
      }),
    })
    if (!res.ok) {
      if (res.status === 401) {
        const err = await parseErrorBody(res)
        if (err && isRevocationCode(err.code)) markSessionRevoked()
      }
      return false
    }
    const data = (await res.json()) as RefreshResponse
    accessToken = data.access_token
    // REM-033: tell the other tabs the token family rotated so they adopt a
    // fresh token instead of racing their own refresh against the same family.
    // The signal carries no token (audit Bug 2).
    if (!suppressBroadcast) writeAuthBroadcast({ t: Date.now(), reason: 'rotated' })
    return true
  } catch {
    return false
  }
}

/** Silent refresh; concurrent callers share one request. */
export function refreshSession(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = performRefresh().finally(() => {
      refreshInFlight = null
    })
  }
  return refreshInFlight
}

/**
 * Adopt another tab's rotation: refresh from the shared HttpOnly cookie without
 * re-broadcasting, so two tabs cannot ping-pong rotations forever.
 */
export function refreshSessionFromBroadcast(): Promise<boolean> {
  suppressBroadcast = true
  return refreshSession().finally(() => {
    suppressBroadcast = false
  })
}

export interface ApiOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  idempotencyKey?: string
  /** Extra request headers (e.g. X-Workspace-Lease on autosave PATCHes). */
  headers?: Record<string, string>
  /** Internal: skip the silent-refresh retry (used by the retry itself). */
  _retried?: boolean
}

async function parseErrorBody(res: Response): Promise<{ code: string; message: string; request_id: string; details: Record<string, unknown> } | null> {
  try {
    const raw = (await res.json()) as { error?: { code?: string; message?: string; request_id?: string; details?: Record<string, unknown> } }
    if (raw && raw.error && typeof raw.error.code === 'string') {
      return {
        code: raw.error.code,
        message: raw.error.message ?? 'Request failed.',
        request_id: raw.error.request_id ?? '',
        details: (raw.error.details as Record<string, unknown>) ?? {},
      }
    }
    return null
  } catch {
    return null
  }
}

/**
 * Normalize a success envelope (REM-023). The API currently returns bare
 * endpoint payloads; if an endpoint ever wraps its payload as a single-key
 * {data: ...} envelope, unwrap it so callers keep dealing with one shape.
 */
export function unwrap<T>(payload: T): T {
  if (payload !== null && typeof payload === 'object' && !Array.isArray(payload)) {
    const record = payload as Record<string, unknown>
    const keys = Object.keys(record)
    if (keys.length === 1 && keys[0] === 'data') {
      const inner = record['data']
      if (inner !== null && typeof inner === 'object') return inner as T
    }
  }
  return payload
}

/* ---------- ETag / 304 cache for GETs (REM-023) ---------- */

const etagCache = new Map<string, { etag: string | null; body: unknown }>()

function cachedBody(path: string): unknown {
  const hit = etagCache.get(path)
  return hit ? hit.body : undefined
}

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  const method = options.method ?? 'GET'
  const headers: Record<string, string> = withCsrfHeader({
    'X-BHCTF-Client': 'web',
    'X-Client-Version': CLIENT_VERSION,
  })
  if (accessToken) headers['Authorization'] = `Bearer ${accessToken}`
  const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData
  if (options.body !== undefined && !isFormData) headers['Content-Type'] = 'application/json'
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
  for (const [name, value] of Object.entries(options.headers ?? {})) headers[name] = value

  // Revalidation only for GETs, and only once the server handed us an ETag
  // (endpoints without ETag support simply ignore the header).
  const isGet = method === 'GET'
  if (isGet) {
    const cached = etagCache.get(path)
    if (cached && cached.etag) headers['If-None-Match'] = cached.etag
  }

  let res: Response
  try {
    res = await fetch(path, {
      method,
      headers,
      credentials: 'include',
      body: options.body === undefined ? undefined : isFormData ? (options.body as FormData) : JSON.stringify(options.body),
    })
  } catch {
    throw new ApiRequestError({
      code: 'NETWORK',
      serverMessage: 'Cannot reach the platform API. Check your connection and retry.',
      status: 0,
      network: true,
    })
  }

  // 304 Not Modified: the ETag'd GET is unchanged, so resolve to the last
  // successful payload (empty when the cache is cold) instead of failing to
  // parse the empty 304 body.
  if (res.status === 304 && isGet) {
    const body = cachedBody(path)
    return (body === undefined ? undefined : body) as T
  }

  // One silent refresh + one retry on an expired access token; an explicit
  // revocation code instead clears the session for every consumer.
  let preParsed: { code: string; message: string; request_id: string; details: Record<string, unknown> } | null = null
  if (res.status === 401 && !options._retried) {
    preParsed = await parseErrorBody(res)
    if (preParsed && isRevocationCode(preParsed.code)) {
      markSessionRevoked()
    } else if (preParsed && preParsed.code === 'AUTH_TOKEN_EXPIRED') {
      const ok = await refreshSession()
      if (ok) return api<T>(path, { ...options, _retried: true })
    }
  }

  if (res.status === 204) return undefined as T

  const data: unknown = await res.json().catch(() => null)

  if (!res.ok) {
    let envelope: { code: string; message: string; request_id: string; details: Record<string, unknown> } | null = preParsed
    if (envelope === null && data && typeof data === 'object' && 'error' in (data as Record<string, unknown>)) {
      const raw = (data as { error?: { code?: string; message?: string; request_id?: string; details?: Record<string, unknown> } }).error
      if (raw && typeof raw.code === 'string') {
        envelope = {
          code: raw.code,
          message: raw.message ?? 'Request failed.',
          request_id: raw.request_id ?? '',
          details: raw.details ?? {},
        }
      }
    }
    throw new ApiRequestError({
      code: envelope?.code ?? `HTTP_${res.status}`,
      serverMessage: envelope?.message ?? `Request failed with status ${res.status}.`,
      requestId: envelope?.request_id ?? res.headers.get('X-Request-Id') ?? '',
      details: envelope?.details ?? {},
      status: res.status,
    })
  }

  const payload = unwrap(data)
  if (isGet) {
    etagCache.set(path, { etag: res.headers.get('ETag'), body: payload })
  }
  return payload as T
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return `bhctf-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}
