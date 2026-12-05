import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, isSessionRevoked, onSessionRevoked, refreshSession, refreshSessionFromBroadcast, setAccessToken } from './api'
import type { Me, LoginResponse, Role } from './types'

export function homePathFor(role: Role): string {
  // Participants land on the server-driven Dashboard; the former demo arena
  // prototype (VITE_ARENA_DEMO) was removed from the module graph entirely,
  // so no build path can route real participants into sample data.
  //
  // REM-002 PR final R3 (reviewer 4 F-7): staff console paths ('/review',
  // '/admin') no longer live in this SHARED module (it ships in the public
  // participant artifact): the participant SPA has no such routes. Since the
  // PR #71 review (finding 4) the SERVER also refuses a valid staff
  // credential at the participant login with 403 AUTH_WRONG_PORTAL (the
  // portal-handoff UI lands with the wrong-portal-notices slice, which
  // renders the notice for that code), so the staff-role branch below is unreachable
  // belt-only: it exists so a future regression still lands somewhere sane
  // instead of crashing on a missing route.
  if (role === 'participant') return '/dashboard'
  return '/'
}

interface AuthContextValue {
  user: Me | null
  /**
   * loading = session restore in flight; authed = signed in; anon = signed out;
   * reconnecting = the refresh failed transiently (network/5xx) and this tab is
   * retrying instead of collapsing to logged-out (F-F-01).
   */
  status: 'loading' | 'authed' | 'anon' | 'reconnecting'
  /**
   * REM-033: true after this session was revoked out from under this tab -
   * either a 401 AUTH_SESSION_REVOKED on any request, or a revocation
   * broadcast from another tab. The authenticated state is cleared when it
   * flips; pages (e.g. Account.tsx, owned separately) read this flag from
   * useAuth() to show a "signed out on another device" banner. It is not
   * auto-dismissed; a successful login resets it.
   */
  sessionRevoked: boolean
  /**
   * F-011 (AUTH_EMAIL_BRIEF.md §5 item 5): an optional organization slug
   * (backend LoginIn.tenant) that scopes the login lookup to one tenant,
   * disambiguating emails registered under several. Omitted or blank keeps
   * the tenant-less request exactly as before.
   */
  login: (email: string, password: string, tenant?: string) => Promise<LoginResponse>
  logout: () => Promise<void>
  refreshMe: () => Promise<void>
  acceptRules: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

// Cross-tab coordination channel written by lib/api.ts (REM-033). The signal is
// tokenless: the access token is never persisted (audit Bug 2).
const AUTH_CHANNEL_NAME = 'auth:broadcast'

interface AuthBroadcastMessage {
  t?: number
  reason?: 'rotated' | 'revoked'
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<Me | null>(null)
  const [status, setStatus] = useState<'loading' | 'authed' | 'anon' | 'reconnecting'>('loading')
  const [sessionRevoked, setSessionRevoked] = useState(false)
  const queryClient = useQueryClient()
  const mounted = useRef(true)
  // Highest broadcast timestamp adopted so far; older/replayed messages are
  // ignored so a stale tab cannot regress a fresher token set.
  const lastBroadcastT = useRef(0)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const loadMe = useCallback(async (): Promise<Me | null> => {
    const me = await api<Me>('/v1/me')
    return me
  }, [])

  // F-F-01: a transient refresh failure (network/5xx) must not collapse the
  // session to logged-out. Retry with bounded backoff; only a definitive
  // revocation or exhausted retries lands on 'anon'.
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const reconnectAttempts = useRef(0)

  const scheduleReconnect = useCallback(
    (attempt: number) => {
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
      if (attempt >= 5) {
        setAccessToken(null)
        setStatus('anon')
        return
      }
      const delay = 1000 * 2 ** attempt
      reconnectTimer.current = setTimeout(() => {
        void refreshSession().then((ok) => {
          if (!mounted.current) return
          if (!ok) {
            if (isSessionRevoked()) {
              setAccessToken(null)
              setStatus('anon')
              return
            }
            reconnectAttempts.current = attempt + 1
            setStatus('reconnecting')
            scheduleReconnect(attempt + 1)
            return
          }
          reconnectAttempts.current = 0
          void loadMe()
            .then((me) => {
              if (!mounted.current || me === null) return
              setUser(me)
              setStatus('authed')
            })
            .catch(() => undefined)
        })
      }, delay)
    },
    [loadMe],
  )

  useEffect(
    () => () => {
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
    },
    [],
  )

  useEffect(() => {
    let cancelled = false
    async function restore() {
      const ok = await refreshSession()
      if (cancelled) return
      if (!ok) {
        if (isSessionRevoked()) {
          setAccessToken(null)
          setStatus('anon')
          return
        }
        reconnectAttempts.current = 0
        setStatus('reconnecting')
        scheduleReconnect(0)
        return
      }
      try {
        const me = await loadMe()
        if (cancelled) return
        setUser(me)
        setStatus(me ? 'authed' : 'anon')
      } catch {
        if (cancelled) return
        setAccessToken(null)
        setStatus('anon')
      }
    }
    void restore()
    return () => {
      cancelled = true
    }
  }, [loadMe, scheduleReconnect])

  // REM-033: adopt session state published by other tabs over BroadcastChannel
  // (the sender never receives its own message, so this only reacts to OTHER
  // tabs): a rotation signal makes this tab refresh its own token from the
  // shared HttpOnly cookie, a revocation signal clears the authenticated state.
  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') return
    let channel: BroadcastChannel
    try {
      channel = new BroadcastChannel(AUTH_CHANNEL_NAME)
    } catch {
      return
    }
    function onMessage(event: MessageEvent) {
      const message = event.data as AuthBroadcastMessage | null
      if (!message || typeof message.t !== 'number' || message.t <= lastBroadcastT.current) return
      lastBroadcastT.current = message.t
      if (message.reason === 'revoked') {
        setAccessToken(null)
        setUser(null)
        setStatus('anon')
        setSessionRevoked(true)
        return
      }
      if (message.reason === 'rotated') {
        // Another tab rotated the family; adopt a fresh token via the cookie
        // without re-broadcasting (refreshSessionFromBroadcast).
        void refreshSessionFromBroadcast()
          .then((ok) => {
            if (!ok || !mounted.current) return
            return loadMe().then((me) => {
              if (!mounted.current || me === null) return
              setUser(me)
              setStatus('authed')
            })
          })
          .catch(() => undefined)
      }
    }
    channel.addEventListener('message', onMessage)
    return () => {
      channel.removeEventListener('message', onMessage)
      channel.close()
    }
  }, [loadMe])

  // REM-033: the fetch wrapper reports a 401 AUTH_SESSION_REVOKED (session
  // revoked on another device / by an admin) so this tab drops its stale
  // authenticated state instead of waiting for the next failing request.
  useEffect(
    () =>
      onSessionRevoked(() => {
        if (!mounted.current) return
        setAccessToken(null)
        setUser(null)
        setStatus('anon')
        setSessionRevoked(true)
      }),
    [],
  )

  const login = useCallback(
    async (email: string, password: string, tenant?: string): Promise<LoginResponse> => {
      // F-011: pass the organization slug ONLY when it is non-empty after
      // trimming; the key is omitted otherwise so an empty field submits the
      // same request body as before (the backend folds blank values into the
      // tenant-less login path).
      const tenantSlug = tenant?.trim()
      const res = await api<LoginResponse>('/v1/auth/login', {
        method: 'POST',
        body: tenantSlug ? { email, password, tenant: tenantSlug } : { email, password },
      })
      setAccessToken(res.access_token)
      const me = await loadMe().catch(() => null)
      setUser(me ?? ({ ...res.user, team: null, rules_accepted: false, rules_version: null } as Me))
      setStatus('authed')
      setSessionRevoked(false)
      return res
    },
    [loadMe],
  )

  const logout = useCallback(async (): Promise<void> => {
    try {
      await api<{ ok: boolean }>('/v1/auth/logout', { method: 'POST' })
    } catch {
      // A failed logout (expired token, offline) still ends the local session.
    }
    setAccessToken(null)
    setUser(null)
    setStatus('anon')
    // F-F-08: drop every cached query so the next account cannot see the
    // previous account's data (clearAllForUser had no callers).
    queryClient.clear()
  }, [queryClient])

  const refreshMe = useCallback(async (): Promise<void> => {
    const me = await loadMe()
    setUser(me)
  }, [loadMe])

  const acceptRules = useCallback(async (): Promise<void> => {
    await api<{ ok: boolean; rules_version: number }>('/v1/me/acceptances', { method: 'POST', body: {} })
    await refreshMe()
  }, [refreshMe])

  const value = useMemo<AuthContextValue>(
    () => ({ user, status, sessionRevoked, login, logout, refreshMe, acceptRules }),
    [user, status, sessionRevoked, login, logout, refreshMe, acceptRules],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}
