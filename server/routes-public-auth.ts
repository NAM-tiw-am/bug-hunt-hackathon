import crypto from 'node:crypto'
import express from 'express'
import rateLimit from 'express-rate-limit'
import { store, RULES_MD } from './store.js'
import {
  appendAudit,
  clearRefreshCookie,
  hashPassword,
  REFRESH_COOKIE,
  requireAdmin,
  requireAuth,
  sendApiError,
  setRefreshCookie,
  signAccessToken,
  STEP_UP_WINDOW_S,
  verifyPassword,
} from './auth.js'
import type { RequestWithAuth } from './auth.js'
import type { Role, UserRecord } from './types.js'

export function createPublicAuthRouter() {
  const router = express.Router()
  const publicAuthLimiter = rateLimit({ windowMs: 15 * 60 * 1000, limit: 3000, standardHeaders: 'draft-8', legacyHeaders: false })
  router.use(publicAuthLimiter)

  router.get('/time', (_req, res) => {
    const now = Date.now()
    res.json({ server_time_ms: now, server_time: new Date(now).toISOString() })
  })

  router.get('/public/event', (_req, res) => {
    const ev = store.activeEvent()
    if (!ev || !['live', 'ready', 'closed', 'finalized'].includes(ev.status)) {
      res.json({ event: null })
      return
    }
    res.json({
      event: {
        slug: ev.slug,
        name: ev.name,
        status: ev.status,
        starts_at: ev.startsAt,
        ends_at: ev.endsAt,
        timezone: ev.timezone,
        duration_minutes: ev.durationMinutes,
        max_participants: ev.maxParticipants,
        max_teams: ev.maxTeams,
        rules_version: ev.rulesVersion,
        format: ev.config?.public_summary ?? {},
      },
    })
  })

  router.get('/public/rules', (_req, res) => {
    const ev = store.activeEvent()
    if (!ev) {
      res.json({ rules: null })
      return
    }
    res.json({
      rules: {
        version: ev.rulesVersion,
        body_markdown: RULES_MD,
        frozen_at: ev.createdAt,
        event_name: ev.name,
      },
    })
  })

  router.post('/auth/login', (req, res) => {
    const r = req as RequestWithAuth
    const email = String(req.body?.email ?? '').trim().toLowerCase()
    const password = String(req.body?.password ?? '')
    if (!email || password.length < 12) {
      sendApiError(req, res, 'AUTH_INVALID_CREDENTIALS')
      return
    }
    const user = Array.from(store.users.values()).find((u) => u.email.toLowerCase() === email)
    if (!user) {
      sendApiError(req, res, 'AUTH_INVALID_CREDENTIALS')
      return
    }
    if (!user.passwordSet) {
      if (user.role !== 'participant' || !store.teamForUser(user.id)) {
        sendApiError(req, res, 'AUTH_INVALID_CREDENTIALS')
        return
      }
      const { salt, hash } = hashPassword(password)
      user.passwordSalt = salt
      user.passwordHash = hash
      user.passwordSet = true
      appendAudit({
        actorId: user.id,
        actorRole: user.role,
        action: 'auth.first_password_claimed',
        entityType: 'user',
        entityId: user.id,
        requestId: r.requestId,
        details: { email: user.email },
      })
    } else if (!verifyPassword(password, user)) {
      sendApiError(req, res, 'AUTH_INVALID_CREDENTIALS')
      return
    }

    const sessionId = crypto.randomUUID()
    const rawRefresh = crypto.randomBytes(32).toString('base64url')
    const nowIso = new Date().toISOString()
    store.sessions.set(sessionId, {
      id: sessionId,
      userId: user.id,
      refreshToken: rawRefresh,
      createdAt: nowIso,
      lastSeenAt: nowIso,
      device: String(req.headers['user-agent'] ?? 'web browser').slice(0, 80),
      revokedAt: null,
      stepUpExpiresAt: null,
    })

    const { token, expiresAt } = signAccessToken(user, sessionId)
    setRefreshCookie(req, res, rawRefresh)
    appendAudit({
      actorId: user.id,
      actorRole: user.role,
      action: 'auth.login',
      entityType: 'user',
      entityId: user.id,
      requestId: r.requestId,
    })
    res.json({
      access_token: token,
      expires_at: expiresAt,
      server_time: nowIso,
      user: {
        id: user.id,
        email: user.email,
        name: user.name,
        role: user.role,
      },
    })
  })

  router.post('/auth/refresh', (req, res) => {
    const rawToken = req.cookies?.[REFRESH_COOKIE]
    if (!rawToken || typeof rawToken !== 'string') {
      sendApiError(req, res, 'AUTH_SESSION_REVOKED', {}, 'No active refresh session.')
      return
    }
    const session = Array.from(store.sessions.values()).find(
      (s) => s.refreshToken === rawToken && s.revokedAt === null,
    )
    if (!session) {
      clearRefreshCookie(req, res)
      sendApiError(req, res, 'AUTH_SESSION_REVOKED')
      return
    }
    const user = store.users.get(session.userId)
    if (!user) {
      clearRefreshCookie(req, res)
      sendApiError(req, res, 'AUTH_SESSION_REVOKED')
      return
    }
    const nextRefresh = crypto.randomBytes(32).toString('base64url')
    session.refreshToken = nextRefresh
    session.lastSeenAt = new Date().toISOString()
    const { token, expiresAt } = signAccessToken(user, session.id)
    setRefreshCookie(req, res, nextRefresh)
    res.json({
      access_token: token,
      expires_at: expiresAt,
      server_time: new Date().toISOString(),
    })
  })

  router.post('/auth/logout', (req, res) => {
    const r = req as RequestWithAuth
    const rawToken = req.cookies?.[REFRESH_COOKIE]
    if (rawToken) {
      for (const s of store.sessions.values()) {
        if (s.refreshToken === rawToken && s.revokedAt === null) {
          s.revokedAt = new Date().toISOString()
        }
      }
    }
    const authHeader = req.headers.authorization || ''
    if (authHeader.startsWith('Bearer ')) {
      try {
        const [, payload] = authHeader.slice(7).split('.')
        const claims = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')) as { sid?: string; sub?: string; role?: string }
        if (claims.sid) {
          const s = store.sessions.get(claims.sid)
          if (s && s.revokedAt === null) s.revokedAt = new Date().toISOString()
          appendAudit({
            actorId: claims.sub ?? null,
            actorRole: claims.role ?? 'unknown',
            action: 'auth.logout',
            entityType: 'session',
            entityId: claims.sid,
            requestId: r.requestId,
          })
        }
      } catch {
        // ignore invalid token during logout
      }
    }
    clearRefreshCookie(req, res)
    res.json({ ok: true })
  })

  router.post('/auth/step-up', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const password = String(req.body?.password ?? '')
    if (!r.userRecord || !r.sessionRecord || !verifyPassword(password, r.userRecord)) {
      sendApiError(req, res, 'AUTH_INVALID_CREDENTIALS')
      return
    }
    const untilMs = Date.now() + STEP_UP_WINDOW_S * 1000
    r.sessionRecord.stepUpExpiresAt = untilMs
    const untilIso = new Date(untilMs).toISOString()
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'auth.step_up',
      entityType: 'session',
      entityId: r.sessionRecord.id,
      requestId: r.requestId,
    })
    res.json({ ok: true, valid_until: untilIso, step_up_expires_at: untilIso })
  })

  router.post('/auth/register', requireAuth, requireAdmin, (req, res) => {
    const r = req as RequestWithAuth
    const email = String(req.body?.email ?? '').trim().toLowerCase()
    const name = String(req.body?.name ?? '').trim()
    const role = String(req.body?.role ?? 'reviewer') as Role
    const password = String(req.body?.password ?? '')
    if (!email || name.length < 2 || password.length < 12 || !['reviewer', 'organizer', 'admin'].includes(role)) {
      sendApiError(req, res, 'VALIDATION_ERROR', { body: 'Valid email, name, staff role, and 12+ char password required.' })
      return
    }
    if (Array.from(store.users.values()).some((u) => u.email.toLowerCase() === email)) {
      sendApiError(req, res, 'VALIDATION_ERROR', { email: 'An account with this email already exists.' })
      return
    }
    const { salt, hash } = hashPassword(password)
    const user: UserRecord = {
      id: crypto.randomUUID(),
      tenantId: store.tenantId,
      email,
      name,
      role,
      passwordSalt: salt,
      passwordHash: hash,
      passwordSet: true,
      tokenVersion: 1,
      createdAt: new Date().toISOString(),
    }
    store.users.set(user.id, user)
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'user.registered',
      entityType: 'user',
      entityId: user.id,
      requestId: r.requestId,
      details: { email, role },
    })
    res.status(201).json({ id: user.id, email: user.email, name: user.name, role: user.role })
  })

  router.get('/me', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const p = r.principal!
    const ev = store.activeEvent()
    const team = store.teamForUser(p.id, ev?.id)
    const rulesVersion = ev ? ev.rulesVersion : null
    const rulesAccepted = rulesVersion !== null ? store.acceptances.has(`${p.id}:${rulesVersion}`) : false

    res.json({
      id: p.id,
      email: p.email,
      name: p.name,
      role: p.role,
      tenant_id: p.tenantId,
      team: team
        ? {
            id: team.id,
            name: team.name,
            join_code: team.joinCode,
            event_id: team.eventId,
            slug: ev?.slug ?? '',
            event_status: ev?.status ?? 'live',
          }
        : null,
      rules_accepted: rulesAccepted,
      rules_version: rulesVersion,
    })
  })

  router.get('/me/sessions', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const sessions = Array.from(store.sessions.values())
      .filter((s) => s.userId === r.principal!.id && s.revokedAt === null)
      .sort((a, b) => b.lastSeenAt.localeCompare(a.lastSeenAt))
      .map((s) => ({
        id: s.id,
        created_at: s.createdAt,
        last_seen_at: s.lastSeenAt,
        device: s.device,
      }))
    res.json(sessions)
  })

  router.delete('/me/sessions/:sessionId', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const sid = String(req.params.sessionId)
    const session = store.sessions.get(sid)
    if (!session || session.userId !== r.principal!.id || session.revokedAt !== null) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    session.revokedAt = new Date().toISOString()
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'auth.session_revoked',
      entityType: 'session',
      entityId: sid,
      requestId: r.requestId,
    })
    res.json({ ok: true })
  })

  router.post('/me/acceptances', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.activeEvent()
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND', {}, 'No published event found.')
      return
    }
    if (req.body?.version !== undefined && req.body?.version !== null && Number(req.body.version) !== ev.rulesVersion) {
      sendApiError(req, res, 'VALIDATION_ERROR', { version: 'Must match the current rules version.' })
      return
    }
    store.acceptances.add(`${r.principal!.id}:${ev.rulesVersion}`)
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'rules.accepted',
      entityType: 'event',
      entityId: ev.id,
      requestId: r.requestId,
      details: { version: ev.rulesVersion },
    })
    res.json({ ok: true, rules_version: ev.rulesVersion })
  })

  router.get('/state', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const p = r.principal!
    const ev = store.activeEvent()
    if (!ev) {
      res.json({ server_time: new Date().toISOString(), round: null, announcements_version: 0, leaderboard_visibility: 'hidden' })
      return
    }
    const stages = store.stagesForEvent(ev.id)
    const classic = stages.filter((s) => s.kind !== 'level').sort((a, b) => b.ordinal - a.ordinal)[0]
    const activeLevel =
      stages.find((s) => s.kind === 'level' && s.status === 'active') ??
      stages.find((s) => s.kind === 'level' && s.status === 'paused') ??
      stages.find((s) => s.kind === 'level')
    const stage = classic ?? activeLevel
    if (!stage) {
      res.json({ server_time: new Date().toISOString(), round: null, announcements_version: 0, leaderboard_visibility: 'hidden' })
      return
    }
    const visibleAnnCount = store.announcements.filter(
      (a) => a.eventId === ev.id && (p.role !== 'participant' || a.audience !== 'staff'),
    ).length
    const snap = store.leaderboardSnapshots.get(stage.id)
    res.json({
      server_time: new Date().toISOString(),
      round: {
        id: stage.id,
        name: stage.name,
        kind: stage.kind,
        status: stage.status,
        event_status: ev.status,
        starts_at: stage.startsAt,
        ends_at_effective: store.effectiveEnd(stage, p.id),
        grace_seconds: stage.graceSeconds,
        paused: stage.status === 'paused',
      },
      rules_version: ev.rulesVersion,
      announcements_version: visibleAnnCount,
      leaderboard_version: snap?.version ?? 0,
      leaderboard_visibility: snap?.visibility ?? 'hidden',
    })
  })

  router.get('/config', requireAuth, (req, res) => {
    const ev = store.activeEvent()
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND', {}, 'No active stage configured yet.')
      return
    }
    const stages = store.stagesForEvent(ev.id)
    const stage = stages.find((s) => s.kind !== 'level') ?? stages[0]
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND', {}, 'No active stage configured yet.')
      return
    }
    const runnerFlag = store.featureFlags.get('flag_runner_enabled')
    const runnerEnabled = Boolean(ev.config?.features?.runner_enabled) && Boolean(runnerFlag?.effectiveEnabled)
    res.json({
      stage_id: stage.id,
      grace_seconds: stage.graceSeconds,
      runner_enabled: runnerEnabled,
      ai_assessment_enabled: Boolean(ev.config?.features?.ai_assessment_enabled),
      scoring_weights: ev.config?.scoring?.weights ?? { functional_test: 0.5, code_review: 0.3, evidence_report: 0.2 },
      ctf_bonus_cap_points: ev.config?.scoring?.ctf_bonus_cap_points ?? 100,
      limits: {
        max_span: stage.config?.max_span ?? 25,
        max_reports_per_file: stage.config?.max_reports_per_file ?? 12,
        max_reports_per_round: stage.config?.max_reports_per_round ?? 80,
      },
      schedule: ev.config?.schedule ?? [],
    })
  })

  router.get('/announcements', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const p = r.principal!
    const ev = req.query.event_id ? store.events.get(String(req.query.event_id)) : store.activeEvent()
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND', {}, 'No active event for announcements.')
      return
    }
    const list = store.announcements
      .filter((a) => a.eventId === ev.id && (p.role !== 'participant' || a.audience !== 'staff'))
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
      .map((a) => ({
        id: a.id,
        event_id: a.eventId,
        severity: a.severity,
        audience: a.audience,
        body: a.body,
        author: a.author,
        created_at: a.createdAt,
      }))
    res.json({
      event_id: ev.id,
      announcements: list,
      next_cursor: null,
    })
  })

  return router
}
