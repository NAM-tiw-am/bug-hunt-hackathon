import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { DEMO_MODE } from '../arena/config'
import { api, onSessionRevoked, refreshSession, refreshSessionFromBroadcast, setAccessToken } from './api'
import type { Me, LoginResponse, Role } from './types'

export function homePathFor(role: Role): string {
  // Demo builds (VITE_ARENA_DEMO explicitly true) land participants in the
  // arena prototype; every other build - flag unset or false - must never
  // route real participants into sample data, so they get the server-driven
  // Dashboard.
  if (role === 'participant') return DEMO_MODE ? '/arena/overview' : '/dashboard'
  if (role === 'reviewer') return '/review'
  return '/admin'
}

interface AuthContextValue {
  user: Me | null
  /** loading = session restore in flight; authed = signed in; anon = signed out */
  status: 'loading' | 'authed' | 'anon'
  /**
   * REM-033: true after this session was revoked out from under this tab -
   * either a 401 AUTH_SESSION_REVOKED on any request, or a revocation
   * broadcast from another tab. The authenticated state is cleared when it
   * flips; pages (e.g. Account.tsx, owned separately) read this flag from
   * useAuth() to show a "signed out on another device" banner. It is not
   * auto-dismissed; a successful login resets it.
   */
  sessionRevoked: boolean
  login: (email: string, password: string) => Promise<LoginResponse>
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
  const [status, setStatus] = useState<'loading' | 'authed' | 'anon'>('loading')
  const [sessionRevoked, setSessionRevoked] = useState(false)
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

  useEffect(() => {
    let cancelled = false
    async function restore() {
      const ok = await refreshSession()
      if (cancelled) return
      if (!ok) {
        setAccessToken(null)
        setStatus('anon')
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
  }, [loadMe])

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
    async (email: string, password: string): Promise<LoginResponse> => {
      const res = await api<LoginResponse>('/v1/auth/login', {
        method: 'POST',
        body: { email, password },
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
  }, [])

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
