import crypto from 'node:crypto'
import type { Request, Response, NextFunction } from 'express'
import { store } from './store.js'
import { ERROR_CATALOG } from './types.js'
import type { Role, UserRecord, SessionRecord } from './types.js'

export const REFRESH_COOKIE = 'bhctf_refresh'
export const ACCESS_TTL_S = Number(process.env.ACCESS_TOKEN_TTL_S || 900)
export const REFRESH_TTL_S = Number(process.env.REFRESH_TOKEN_TTL_S || 604800)
export const STEP_UP_WINDOW_S = 300

const SIGNING_KEY = process.env.JWT_SECRET || crypto.randomBytes(32).toString('hex')

export class HttpApiError extends Error {
  code: string
  status: number
  details: Record<string, unknown>

  constructor(code: string, details: Record<string, unknown> = {}, message?: string) {
    const [status, defaultMsg] = ERROR_CATALOG[code] ?? [400, 'Request failed.']
    super(message ?? defaultMsg)
    this.code = code
    this.status = status
    this.details = details
  }
}

export function sendApiError(
  req: Request,
  res: Response,
  code: string,
  details: Record<string, unknown> = {},
  message?: string,
): void {
  const [status, defaultMsg] = ERROR_CATALOG[code] ?? [400, 'Request failed.']
  const requestId = (req as RequestWithAuth).requestId ?? '-'
  res.setHeader('X-Request-Id', requestId)
  res.status(status).json({
    error: {
      code,
      message: message ?? defaultMsg,
      request_id: requestId,
      details,
    },
  })
}

export function hashPassword(password: string, salt?: string): { salt: string; hash: string } {
  const actualSalt = salt ?? crypto.randomBytes(16).toString('hex')
  const derived = crypto.scryptSync(password, actualSalt, 32).toString('hex')
  return { salt: actualSalt, hash: derived }
}

export function verifyPassword(password: string, user: Pick<UserRecord, 'passwordSalt' | 'passwordHash'>): boolean {
  if (!user.passwordHash || !user.passwordSalt) return false
  const derived = crypto.scryptSync(password, user.passwordSalt, 32)
  const stored = Buffer.from(user.passwordHash, 'hex')
  if (derived.length !== stored.length) return false
  return crypto.timingSafeEqual(derived, stored)
}

interface TokenClaims {
  sub: string
  sid: string
  role: Role
  tv: number
  iat: number
  exp: number
}

function b64url(input: Buffer | string): string {
  return Buffer.from(input).toString('base64url')
}

export function signAccessToken(user: UserRecord, sessionId: string): { token: string; expiresAt: string } {
  const nowSec = Math.floor(Date.now() / 1000)
  const expSec = nowSec + ACCESS_TTL_S
  const header = b64url(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))
  const payload = b64url(
    JSON.stringify({
      sub: user.id,
      sid: sessionId,
      role: user.role,
      tv: user.tokenVersion,
      iat: nowSec,
      exp: expSec,
    } satisfies TokenClaims),
  )
  const sig = crypto.createHmac('sha256', SIGNING_KEY).update(`${header}.${payload}`).digest('base64url')
  return {
    token: `${header}.${payload}.${sig}`,
    expiresAt: new Date(expSec * 1000).toISOString(),
  }
}

export function verifyAccessToken(token: string): TokenClaims {
  const parts = token.split('.')
  if (parts.length !== 3) throw new HttpApiError('AUTH_TOKEN_EXPIRED')
  const [header, payload, sig] = parts
  const expected = crypto.createHmac('sha256', SIGNING_KEY).update(`${header}.${payload}`).digest('base64url')
  const sigBuf = Buffer.from(sig)
  const expBuf = Buffer.from(expected)
  if (sigBuf.length !== expBuf.length || !crypto.timingSafeEqual(sigBuf, expBuf)) {
    throw new HttpApiError('AUTH_SESSION_REVOKED')
  }
  let claims: TokenClaims
  try {
    claims = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')) as TokenClaims
  } catch {
    throw new HttpApiError('AUTH_SESSION_REVOKED')
  }
  if (claims.exp < Math.floor(Date.now() / 1000)) {
    throw new HttpApiError('AUTH_TOKEN_EXPIRED')
  }
  return claims
}

export function setRefreshCookie(req: Request, res: Response, rawToken: string): void {
  const isHttps = req.secure || req.headers['x-forwarded-proto'] === 'https'
  res.cookie(REFRESH_COOKIE, rawToken, {
    maxAge: REFRESH_TTL_S * 1000,
    httpOnly: true,
    secure: isHttps,
    sameSite: 'lax',
    path: '/v1/auth/refresh',
  })
  // Readable companion cookie: the client echoes it back as the x-csrf-token
  // header, which csrfProtect in server.ts compares against this value.
  res.cookie('csrf-token', crypto.randomBytes(32).toString('base64url'), {
    httpOnly: false,
    sameSite: 'lax',
    path: '/',
  })
}

export function clearRefreshCookie(req: Request, res: Response): void {
  const isHttps = req.secure || req.headers['x-forwarded-proto'] === 'https'
  res.clearCookie(REFRESH_COOKIE, {
    httpOnly: true,
    secure: isHttps,
    sameSite: 'lax',
    path: '/v1/auth/refresh',
  })
  res.clearCookie('csrf-token', {
    httpOnly: false,
    sameSite: 'lax',
    path: '/',
  })
}

export interface RequestWithAuth extends Request {
  requestId: string
  principal?: {
    id: string
    email: string
    name: string
    role: Role
    tenantId: string
    sessionId: string
  }
  userRecord?: UserRecord
  sessionRecord?: SessionRecord
}

export function requestContextMiddleware(req: Request, res: Response, next: NextFunction): void {
  const r = req as RequestWithAuth
  r.requestId = (req.headers['x-request-id'] as string) || crypto.randomUUID()
  res.setHeader('X-Request-Id', r.requestId)
  next()
}

export function requireAuth(req: Request, res: Response, next: NextFunction): void {
  const r = req as RequestWithAuth
  const auth = req.headers.authorization || ''
  if (!auth.startsWith('Bearer ')) {
    sendApiError(req, res, 'AUTH_TOKEN_EXPIRED', {}, 'Authentication required.')
    return
  }
  const token = auth.slice(7).trim()
  let claims: TokenClaims
  try {
    claims = verifyAccessToken(token)
  } catch (err) {
    if (err instanceof HttpApiError) {
      sendApiError(req, res, err.code, err.details, err.message)
      return
    }
    sendApiError(req, res, 'AUTH_SESSION_REVOKED')
    return
  }
  const user = store.users.get(claims.sub)
  const session = store.sessions.get(claims.sid)
  if (!user || !session || session.revokedAt !== null || user.tokenVersion !== claims.tv) {
    sendApiError(req, res, 'AUTH_SESSION_REVOKED')
    return
  }
  session.lastSeenAt = new Date().toISOString()
  r.userRecord = user
  r.sessionRecord = session
  r.principal = {
    id: user.id,
    email: user.email,
    name: user.name,
    role: user.role,
    tenantId: user.tenantId,
    sessionId: session.id,
  }
  next()
}

export function requireRole(...roles: Role[]) {
  return (req: Request, res: Response, next: NextFunction): void => {
    const r = req as RequestWithAuth
    if (!r.principal) {
      sendApiError(req, res, 'AUTH_TOKEN_EXPIRED')
      return
    }
    if (!roles.includes(r.principal.role)) {
      sendApiError(req, res, 'AUTH_FORBIDDEN')
      return
    }
    next()
  }
}

export const requireStaff = requireRole('reviewer', 'organizer', 'admin')
export const requireOrganizer = requireRole('organizer', 'admin')
export const requireAdmin = requireRole('admin')

export function requireStepUp(req: Request, res: Response, next: NextFunction): void {
  const r = req as RequestWithAuth
  if (!r.sessionRecord || !r.sessionRecord.stepUpExpiresAt || r.sessionRecord.stepUpExpiresAt < Date.now()) {
    sendApiError(req, res, 'ADMIN_STEP_UP_REQUIRED')
    return
  }
  next()
}

export function requireRulesAccepted(req: Request, res: Response, next: NextFunction): void {
  const r = req as RequestWithAuth
  if (!r.principal) {
    sendApiError(req, res, 'AUTH_TOKEN_EXPIRED')
    return
  }
  const event = store.activeEvent()
  if (event && r.principal.role === 'participant') {
    const key = `${r.principal.id}:${event.rulesVersion}`
    if (!store.acceptances.has(key)) {
      sendApiError(req, res, 'RULES_NOT_ACCEPTED')
      return
    }
  }
  next()
}

export function appendAudit(params: {
  actorId: string | null
  actorRole: string
  action: string
  entityType: string
  entityId: string | null
  requestId: string
  details?: Record<string, any> | null
}): void {
  const seq = store.auditEntries.length + 1
  const prevHash = store.auditEntries.length > 0 ? store.auditEntries[store.auditEntries.length - 1].entryHash : 'GENESIS'
  const ts = new Date().toISOString()
  const payload = JSON.stringify({
    seq,
    ts,
    actorId: params.actorId,
    actorRole: params.actorRole,
    action: params.action,
    entityType: params.entityType,
    entityId: params.entityId,
    requestId: params.requestId,
    details: params.details ?? null,
    prevHash,
  })
  const entryHash = crypto.createHmac('sha256', SIGNING_KEY).update(payload).digest('hex')
  store.auditEntries.push({
    seq,
    ts,
    actorId: params.actorId,
    actorRole: params.actorRole,
    action: params.action,
    entityType: params.entityType,
    entityId: params.entityId,
    requestId: params.requestId,
    details: params.details ?? null,
    prevHash,
    entryHash,
  })
}
