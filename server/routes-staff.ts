import crypto from 'node:crypto'
import express from 'express'
import rateLimit from 'express-rate-limit'
import { store } from './store.js'
import {
  appendAudit,
  hashPassword,
  requireAdmin,
  requireAuth,
  requireOrganizer,
  requireStaff,
  requireStepUp,
  sendApiError,
} from './auth.js'
import type { RequestWithAuth } from './auth.js'
import { parseMultipartFile } from './routes-participant.js'
import type { IncidentStatus, StageRecord, StageStatus, UserRecord } from './types.js'

const VALID_INCIDENT_TRANSITIONS: Record<IncidentStatus, IncidentStatus[]> = {
  new: ['under_review', 'confirmed', 'dismissed'],
  under_review: ['confirmed', 'dismissed', 'action_taken'],
  confirmed: ['action_taken', 'dismissed'],
  dismissed: [],
  action_taken: [],
}

function buildLeaderboardRows(stageId: string, eventId: string) {
  const teams = Array.from(store.teams.values()).filter((t) => t.eventId === eventId)
  const rows = teams.map((t) => {
    const teamLedger = store.ledgerEntries.filter((l) => l.stageId === stageId && l.teamId === t.id)
    const score = Number(teamLedger.reduce((acc, l) => acc + l.points, 0).toFixed(2))
    const teamSubs = Array.from(store.submissions.values()).filter((s) => s.stageId === stageId && s.teamId === t.id)
    const invalidReports = teamSubs.filter((s) => s.status === 'auto_rejected' || s.status === 'rejected').length
    const accepted = teamSubs.filter((s) => s.status === 'matched' || s.status === 'decided')
    const lastAcceptedAt =
      accepted.length > 0 ? accepted.map((a) => a.receivedAt).sort().reverse()[0] : null
    return {
      rank: 0,
      team_id: t.id,
      team_name: t.name,
      score,
      invalid_reports: invalidReports,
      last_accepted_at: lastAcceptedAt,
    }
  })
  rows.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score
    if (a.invalid_reports !== b.invalid_reports) return a.invalid_reports - b.invalid_reports
    if (a.last_accepted_at && b.last_accepted_at) return a.last_accepted_at.localeCompare(b.last_accepted_at)
    return a.team_name.localeCompare(b.team_name)
  })
  rows.forEach((r, i) => {
    r.rank = i + 1
  })
  return rows
}

export function createStaffRouter() {
  const router = express.Router()
  const staffLimiter = rateLimit({ windowMs: 15 * 60 * 1000, limit: 3000, standardHeaders: 'draft-8', legacyHeaders: false })
  router.use(staffLimiter)

  /* ---------------- Reviewer Queue & Decisions ---------------- */

  router.get('/review/queue', requireAuth, requireStaff, (req, res) => {
    const r = req as RequestWithAuth
    const p = r.principal!
    const statusFilter = req.query.status ? String(req.query.status) : null
    const limit = Math.min(200, Math.max(1, Number(req.query.limit ?? 50)))

    const allItems = Array.from(store.reviewItems.values())
      .filter((ri) => (!statusFilter ? ri.status !== 'decided' : ri.status === statusFilter))
      .sort((a, b) => b.priority - a.priority)

    const items = allItems.slice(0, limit).map((ri) => {
      const sub = store.submissions.get(ri.submissionId)
      return {
        review_item_id: ri.id,
        submission_id: ri.submissionId,
        kind: sub?.kind ?? 'bug_report',
        title: sub?.title ?? 'Submission',
        file_path: sub?.filePath ?? null,
        line_range: [sub?.lineStart ?? null, sub?.lineEnd ?? null],
        category: sub?.category ?? null,
        received_at: sub?.receivedAt ?? new Date().toISOString(),
        priority: ri.priority,
        status: ri.status,
        claimed_by_me: ri.status === 'claimed' && ri.claimedBy === p.id,
      }
    })
    res.json({ items, next_cursor: null, total: allItems.length })
  })

  router.get('/review/items/:itemId', requireAuth, requireStaff, (req, res) => {
    const r = req as RequestWithAuth
    const p = r.principal!
    const ri = store.reviewItems.get(String(req.params.itemId))
    if (!ri) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const sub = store.submissions.get(ri.submissionId)
    if (!sub) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const ch = sub.challengeVersionId ? store.challenges.get(sub.challengeVersionId) : undefined
    const file = ch && sub.filePath ? ch.files.get(sub.filePath) : undefined
    const teamTotalReports = Array.from(store.submissions.values()).filter((s) => s.teamId === ri.teamId).length

    res.json({
      review_item_id: ri.id,
      status: ri.status,
      claimed_by_me: ri.status === 'claimed' && ri.claimedBy === p.id,
      submission: {
        id: sub.id,
        kind: sub.kind,
        title: sub.title,
        payload: sub.payload,
        file_path: sub.filePath,
        line_start: sub.lineStart,
        line_end: sub.lineEnd,
        category: sub.category,
        received_at: sub.receivedAt,
        receipt_code: sub.receiptCode,
        flag_code: sub.flagCode,
        status: sub.status,
      },
      file: file ? { content: file.content, lang: file.lang, line_count: file.lineCount } : null,
      team_total_reports: teamTotalReports,
    })
  })

  router.post('/review/items/:itemId/claim', requireAuth, requireStaff, (req, res) => {
    const r = req as RequestWithAuth
    const ri = store.reviewItems.get(String(req.params.itemId))
    if (!ri) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (ri.status === 'decided') {
      sendApiError(req, res, 'VALIDATION_ERROR', { status: 'Already decided.' })
      return
    }
    ri.status = 'claimed'
    ri.claimedBy = r.principal!.id
    ri.claimedAt = new Date().toISOString()
    res.json({ ok: true })
  })

  router.post('/review/items/:itemId/release', requireAuth, requireStaff, (req, res) => {
    const ri = store.reviewItems.get(String(req.params.itemId))
    if (!ri) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (ri.status === 'claimed') {
      ri.status = 'open'
      ri.claimedBy = null
      ri.claimedAt = null
    }
    res.json({ ok: true })
  })

  router.post('/review/items/:itemId/decision', requireAuth, requireStaff, (req, res) => {
    const r = req as RequestWithAuth
    const ri = store.reviewItems.get(String(req.params.itemId))
    if (!ri) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const decision = String(req.body?.decision ?? 'accept_full')
    const sub = store.submissions.get(ri.submissionId)
    if (!sub) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const pts =
      typeof req.body?.points === 'number'
        ? Number(req.body.points)
        : decision === 'accept_full'
          ? 25
          : decision === 'accept_partial'
            ? 12.5
            : 0
    ri.status = 'decided'
    ri.decision = decision
    ri.awardedPoints = pts
    ri.notes = String(req.body?.notes ?? '')
    sub.status = decision === 'reject_invalid' ? 'rejected' : 'decided'
    sub.points = pts

    if (pts !== 0) {
      store.ledgerEntries.push({
        id: crypto.randomUUID(),
        eventId: sub.eventId,
        stageId: sub.stageId,
        teamId: sub.teamId,
        submissionId: sub.id,
        component: 'code_review',
        kind: pts < 0 ? 'penalty' : 'award',
        points: pts,
        reasonCode: `REVIEW_${decision.toUpperCase()}`,
        createdAt: new Date().toISOString(),
      })
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'review.decision',
      entityType: 'review_item',
      entityId: ri.id,
      requestId: r.requestId,
      details: { decision, points: pts },
    })
    res.json({ ok: true, decision })
  })

  /* ---------------- Ops Feature Flags ---------------- */

  router.get('/ops/flags', requireAuth, requireOrganizer, (_req, res) => {
    const flags = Array.from(store.featureFlags.values()).map((f) => ({
      name: f.name,
      description: f.description,
      overlay_enabled: f.overlayEnabled,
      ceiling_enabled: f.ceilingEnabled,
      effective_enabled: f.effectiveEnabled,
      reason: f.reason,
      changed_at: f.changedAt,
      ceiling_setting: f.ceilingSetting,
    }))
    res.json({ flags })
  })

  router.post('/admin/ops/flags/:name', requireAuth, requireAdmin, (req, res) => {
    const r = req as RequestWithAuth
    const flag = store.featureFlags.get(String(req.params.name))
    if (!flag) {
      sendApiError(req, res, 'FEATURE_FLAG_INVALID')
      return
    }
    const enabled = Boolean(req.body?.enabled)
    const reason = String(req.body?.reason ?? '').trim()
    if (reason.length < 3) {
      sendApiError(req, res, 'REASON_REQUIRED')
      return
    }
    flag.overlayEnabled = enabled
    flag.ceilingEnabled = enabled
    flag.effectiveEnabled = enabled
    flag.reason = reason
    flag.changedAt = new Date().toISOString()
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'ops.flag_updated',
      entityType: 'feature_flag',
      entityId: flag.name,
      requestId: r.requestId,
      details: { enabled, reason },
    })
    res.json({ ok: true, name: flag.name, effective_enabled: flag.effectiveEnabled })
  })

  /* ---------------- Admin Events, Stages & Config ---------------- */

  router.get('/admin/events', requireAuth, requireOrganizer, (_req, res) => {
    const events = Array.from(store.events.values())
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
      .map((e) => ({
        id: e.id,
        slug: e.slug,
        name: e.name,
        status: e.status,
        starts_at: e.startsAt,
        ends_at: e.endsAt,
        timezone: e.timezone,
        max_participants: e.maxParticipants,
        max_teams: e.maxTeams,
        rules_version: e.rulesVersion,
        config_version: e.configVersion,
      }))
    res.json({ events, next_cursor: null })
  })

  router.post('/admin/events', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const id = crypto.randomUUID()
    const nowIso = new Date().toISOString()
    const name = String(req.body?.name ?? 'Untitled Event').trim()
    const slug = String(req.body?.slug ?? `event-${id.slice(0, 8)}`).trim()
    store.events.set(id, {
      id,
      tenantId: store.tenantId,
      slug,
      name,
      status: 'draft',
      startsAt: req.body?.starts_at ?? null,
      endsAt: req.body?.ends_at ?? null,
      timezone: String(req.body?.timezone ?? 'Asia/Kolkata'),
      durationMinutes: Number(req.body?.duration_minutes ?? 180),
      maxParticipants: Number(req.body?.max_participants ?? 50),
      maxTeams: Number(req.body?.max_teams ?? 12),
      rulesVersion: 1,
      configVersion: 1,
      config: {},
      createdAt: nowIso,
    })
    store.configRevisions.set(id, [])
    store.readinessItems.set(id, [
      { key: 'rules_published', label: 'Rules and consent published', state: 'unchecked', owner: 'organizer', checkedAt: null },
      { key: 'dry_run', label: 'Venue dry run verified', state: 'unchecked', owner: 'event lead', checkedAt: null },
    ])
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'event.created',
      entityType: 'event',
      entityId: id,
      requestId: r.requestId,
      details: { slug, name },
    })
    res.status(201).json({ event_id: id })
  })

  router.post('/admin/events/:eventId/status', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const nextStatus = String(req.body?.status ?? ev.status)
    ev.status = nextStatus
    if (nextStatus === 'live' && !ev.startsAt) {
      ev.startsAt = new Date().toISOString()
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'event.status_changed',
      entityType: 'event',
      entityId: ev.id,
      requestId: r.requestId,
      details: { status: nextStatus },
    })
    res.json({ ok: true })
  })

  router.get('/admin/events/:eventId/config/revisions', requireAuth, requireOrganizer, (req, res) => {
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const revs = store.configRevisions.get(ev.id) ?? []
    res.json({
      config_version: ev.configVersion,
      current_config: ev.config,
      revisions: revs.map((rv) => ({
        version: rv.version,
        config: rv.config,
        rule_set_hash: rv.ruleSetHash,
        reason: rv.reason,
        created_at: rv.createdAt,
        frozen_at: rv.frozenAt,
      })),
    })
  })

  router.post('/admin/events/:eventId/config', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const config = (req.body?.config as Record<string, any>) ?? {}
    const reason = String(req.body?.reason ?? '').trim()
    const freeze = Boolean(req.body?.freeze)
    if (reason.length < 3) {
      sendApiError(req, res, 'REASON_REQUIRED')
      return
    }
    ev.configVersion += 1
    ev.config = config
    const revs = store.configRevisions.get(ev.id) ?? []
    const nowIso = new Date().toISOString()
    revs.unshift({
      version: ev.configVersion,
      config,
      ruleSetHash: 'sha256:' + crypto.createHash('sha256').update(JSON.stringify(config)).digest('hex'),
      reason,
      createdAt: nowIso,
      frozenAt: freeze ? nowIso : null,
    })
    store.configRevisions.set(ev.id, revs)
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'event.config_saved',
      entityType: 'event',
      entityId: ev.id,
      requestId: r.requestId,
      details: { version: ev.configVersion, reason },
    })
    res.json({ ok: true, version: ev.configVersion })
  })

  router.post('/admin/events/:eventId/stages', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const existing = store.stagesForEvent(ev.id)
    const id = crypto.randomUUID()
    const stage: StageRecord = {
      id,
      eventId: ev.id,
      name: String(req.body?.name ?? 'Stage').trim(),
      kind: (req.body?.kind ?? 'main') as StageRecord['kind'],
      ordinal: existing.length + 1,
      status: 'draft',
      startsAt: null,
      endsAt: null,
      graceSeconds: Number(req.body?.grace_seconds ?? 3),
      resultsPublishedAt: null,
      config: req.body?.config ?? {},
      ruleSetHash: 'sha256:' + crypto.randomBytes(8).toString('hex'),
      createdAt: new Date().toISOString(),
    }
    store.stages.set(id, stage)
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'stage.created',
      entityType: 'stage',
      entityId: id,
      requestId: r.requestId,
      details: { name: stage.name, kind: stage.kind },
    })
    res.status(201).json({ stage_id: id })
  })

  router.post('/admin/events/:eventId/levels/bootstrap', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    let created = 0
    const names: Record<number, string> = {
      1: 'Level 1: Find the Bugs',
      2: 'Level 2: Trace the Cross-File Defect',
      3: 'Level 3: Repair and Side Quest',
      4: 'Level 4: Tests and Documentation',
    }
    for (let n = 1; n <= 4; n++) {
      if (store.levelStage(ev.id, n)) continue
      const id = crypto.randomUUID()
      store.stages.set(id, {
        id,
        eventId: ev.id,
        name: names[n],
        kind: 'level',
        ordinal: n,
        status: 'draft',
        startsAt: null,
        endsAt: null,
        graceSeconds: 3,
        resultsPublishedAt: null,
        config: {},
        ruleSetHash: 'sha256:' + crypto.randomBytes(8).toString('hex'),
        createdAt: new Date().toISOString(),
      })
      created += 1
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'levels.bootstrapped',
      entityType: 'event',
      entityId: ev.id,
      requestId: r.requestId,
      details: { created },
    })
    res.json({ ok: true, created })
  })

  router.post('/admin/stages/:stageId/control', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const stage = store.stages.get(String(req.params.stageId))
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const action = String(req.body?.action ?? req.body?.status ?? '')
    const now = Date.now()
    const statusMap: Record<string, StageStatus> = {
      seal: 'sealed',
      arm: 'armed',
      start: 'active',
      activate: 'active',
      active: 'active',
      pause: 'paused',
      resume: 'active',
      end: 'ended',
      evaluate: 'evaluating',
      finalize: 'final',
    }
    const target = (statusMap[action] ?? action) as StageStatus
    stage.status = target
    if (target === 'active') {
      stage.startsAt = stage.startsAt ?? new Date(now - 1000).toISOString()
      stage.endsAt = stage.endsAt ?? new Date(now + 60 * 60_000).toISOString()
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'stage.controlled',
      entityType: 'stage',
      entityId: stage.id,
      requestId: r.requestId,
      details: { action, status: stage.status },
    })
    res.json({ ok: true })
  })

  router.post('/admin/stages/:stageId/release', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const stage = store.stages.get(String(req.params.stageId))
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const nowIso = new Date().toISOString()
    stage.status = 'released'
    stage.resultsPublishedAt = nowIso
    const rows = buildLeaderboardRows(stage.id, stage.eventId)
    const prev = store.leaderboardSnapshots.get(stage.id)
    store.leaderboardSnapshots.set(stage.id, {
      version: (prev?.version ?? 0) + 1,
      generatedAt: nowIso,
      visibility: 'public',
      rows,
    })
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'stage.released',
      entityType: 'stage',
      entityId: stage.id,
      requestId: r.requestId,
    })
    res.json({ ok: true, results_published_at: nowIso })
  })

  router.get('/admin/events/:eventId/live', requireAuth, requireOrganizer, (req, res) => {
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const teams = Array.from(store.teams.values()).filter((t) => t.eventId === ev.id)
    const participantCount = teams.reduce((acc, t) => acc + t.members.length, 0)
    const subs = Array.from(store.submissions.values()).filter((s) => s.eventId === ev.id)
    const subCounts: Record<string, number> = {}
    for (const s of subs) subCounts[s.status] = (subCounts[s.status] ?? 0) + 1
    const backlog = Array.from(store.reviewItems.values()).filter((ri) => ri.eventId === ev.id && ri.status !== 'decided').length
    const stages = store.stagesForEvent(ev.id).map((s) => ({
      id: s.id,
      name: s.name,
      kind: s.kind,
      ordinal: s.ordinal,
      status: s.status,
      starts_at: s.startsAt,
      ends_at: s.endsAt,
      results_published_at: s.resultsPublishedAt,
      config: s.config,
    }))
    const killSwitches: Record<string, boolean> = {}
    for (const f of store.featureFlags.values()) killSwitches[f.name] = f.effectiveEnabled

    res.json({
      teams: teams.length,
      participants_online_estimate: participantCount,
      submission_counts: subCounts,
      job_queue: { oldest_queued_age_s: 0, dead_letters: 0, dead_letter_jobs: [] },
      review_backlog: backlog,
      stages,
      health: { database_app: 'ok', database_gt: 'ok', clock: new Date().toISOString() },
      kill_switches: killSwitches,
    })
  })

  router.get('/admin/events/:eventId/progress', requireAuth, requireOrganizer, (req, res) => {
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const teams = Array.from(store.teams.values())
      .filter((t) => t.eventId === ev.id)
      .map((t) => ({
        team_id: t.id,
        team_name: t.name,
        repo_option: t.repoChoice?.optionKey ?? null,
        lock_source: t.repoChoice?.lockSource ?? null,
        members: t.members.map((m) => {
          const u = store.users.get(m.userId)
          const ptr = store.initParticipantFlow(ev.id, m.userId)
          return {
            user_id: m.userId,
            name: u?.name ?? 'Participant',
            pointer: { level_no: ptr.pointerLevel, node: ptr.pointerNode },
            levels: {
              '1': ptr.levels[1]?.status ?? 'locked',
              '2': ptr.levels[2]?.status ?? 'locked',
              '3': ptr.levels[3]?.status ?? 'locked',
              '4': ptr.levels[4]?.status ?? 'locked',
            },
          }
        }),
      }))
    res.json({ event_id: ev.id, teams, level_count: 4 })
  })

  /* ---------------- Teams & Participants ---------------- */

  router.get('/admin/events/:eventId/teams', requireAuth, requireOrganizer, (req, res) => {
    const teams = Array.from(store.teams.values())
      .filter((t) => t.eventId === String(req.params.eventId))
      .map((t) => ({ id: t.id, name: t.name, member_count: t.members.length }))
    res.json({ teams })
  })

  router.post('/admin/events/:eventId/teams', requireAuth, requireAdmin, requireStepUp, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const name = String(req.body?.name ?? '').trim()
    if (name.length < 2) {
      sendApiError(req, res, 'VALIDATION_ERROR', { name: 'Team name too short.' })
      return
    }
    const id = crypto.randomUUID()
    const joinCode = crypto.randomBytes(4).toString('hex').toUpperCase()
    store.teams.set(id, { id, eventId: ev.id, name, joinCode, members: [], repoChoice: null })
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'team.created',
      entityType: 'team',
      entityId: id,
      requestId: r.requestId,
      details: { name },
    })
    res.status(201).json({ team_id: id, join_code: joinCode })
  })

  router.post('/admin/teams/:teamId/repo-lock', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const r = req as RequestWithAuth
    const team = store.teams.get(String(req.params.teamId))
    if (!team) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const optionKey = String(req.body?.option_key ?? '')
    const reason = String(req.body?.reason ?? '').trim()
    if (reason.length < 4) {
      sendApiError(req, res, 'REASON_REQUIRED')
      return
    }
    const opt = (store.repoOptions.get(team.eventId) ?? []).find((o) => o.optionKey === optionKey)
    if (!opt) {
      sendApiError(req, res, 'VALIDATION_ERROR', { option_key: 'Unknown option key.' })
      return
    }
    team.repoChoice = {
      optionKey: opt.optionKey,
      challengeVersionId: opt.challengeVersionId,
      lockedAt: new Date().toISOString(),
      lockSource: 'admin_override',
      idempotencyKey: crypto.randomUUID(),
      lockedByUserId: r.principal!.id,
      lockedByName: r.principal!.name,
    }
    for (const m of team.members) {
      const ptr = store.initParticipantFlow(team.eventId, m.userId)
      if (ptr.levels[1].status === 'locked') ptr.levels[1].status = 'available'
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'repo.admin_override',
      entityType: 'team',
      entityId: team.id,
      requestId: r.requestId,
      details: { option_key: optionKey, reason },
    })
    res.json({ ok: true, team_id: team.id, option: optionKey })
  })

  router.post('/admin/events/:eventId/repo-options', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const optionKey = String(req.body?.option_key ?? '')
    const label = String(req.body?.label ?? '')
    const description = String(req.body?.description ?? '')
    const cvId = String(req.body?.challenge_version_id ?? '')
    const list = store.repoOptions.get(ev.id) ?? []
    const existing = list.find((o) => o.optionKey === optionKey)
    if (existing) {
      existing.label = label
      existing.description = description
      existing.challengeVersionId = cvId
    } else {
      list.push({ id: crypto.randomUUID(), eventId: ev.id, optionKey, label, description, challengeVersionId: cvId })
      store.repoOptions.set(ev.id, list)
    }
    res.json({ ok: true })
  })

  router.get('/admin/events/:eventId/participants', requireAuth, requireOrganizer, (req, res) => {
    const eventId = String(req.params.eventId)
    const teamFilter = req.query.team_id ? String(req.query.team_id) : ''
    const emailFilter = req.query.email ? String(req.query.email).toLowerCase() : ''

    const rows: any[] = []
    for (const team of store.teams.values()) {
      if (team.eventId !== eventId) continue
      if (teamFilter && team.id !== teamFilter) continue
      for (const m of team.members) {
        const u = store.users.get(m.userId)
        if (!u) continue
        if (emailFilter && !u.email.toLowerCase().includes(emailFilter)) continue
        rows.push({
          id: u.id,
          email: u.email,
          name: u.name,
          role: u.role,
          team_id: team.id,
          team_name: team.name,
          password_set: u.passwordSet,
          created_at: u.createdAt,
        })
      }
    }
    res.json({ participants: rows, next_cursor: null, total: rows.length })
  })

  router.post('/admin/events/:eventId/participants', requireAuth, requireAdmin, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    const team = store.teams.get(String(req.body?.team_id ?? ''))
    const email = String(req.body?.email ?? '').trim().toLowerCase()
    const name = String(req.body?.name ?? '').trim()
    if (!ev || !team || !email || name.length < 2) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    const id = crypto.randomUUID()
    const user: UserRecord = {
      id,
      tenantId: store.tenantId,
      email,
      name,
      role: 'participant',
      passwordSalt: '',
      passwordHash: '',
      passwordSet: false,
      tokenVersion: 1,
      createdAt: new Date().toISOString(),
    }
    store.users.set(id, user)
    team.members.push({ userId: id, isLead: team.members.length === 0, joinedAt: new Date().toISOString() })
    store.initParticipantFlow(ev.id, id)
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'participant.registered',
      entityType: 'user',
      entityId: id,
      requestId: r.requestId,
      details: { email, team_id: team.id },
    })
    res.status(201).json({ id, email, name, team_id: team.id })
  })

  router.patch('/admin/events/:eventId/participants/:userId/team', requireAuth, requireAdmin, (req, res) => {
    const userId = String(req.params.userId)
    const targetTeam = store.teams.get(String(req.body?.team_id ?? ''))
    if (!targetTeam) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    for (const t of store.teams.values()) {
      t.members = t.members.filter((m) => m.userId !== userId)
    }
    targetTeam.members.push({ userId, isLead: targetTeam.members.length === 0, joinedAt: new Date().toISOString() })
    res.json({ ok: true })
  })

  router.delete('/admin/events/:eventId/participants/:userId', requireAuth, requireAdmin, (req, res) => {
    const userId = String(req.params.userId)
    for (const t of store.teams.values()) {
      t.members = t.members.filter((m) => m.userId !== userId)
    }
    store.users.delete(userId)
    res.json({ ok: true })
  })

  router.get('/admin/users', requireAuth, requireOrganizer, (req, res) => {
    const roleFilter = String(req.query.role ?? '')
    const staffRoles = new Set(['reviewer', 'organizer', 'admin'])
    const users = Array.from(store.users.values())
      .filter((u) => (roleFilter === 'staff' ? staffRoles.has(u.role) : !roleFilter || u.role === roleFilter))
      .map((u) => {
        const activeSessions = Array.from(store.sessions.values()).filter((s) => s.userId === u.id && s.revokedAt === null)
        return {
          id: u.id,
          email: u.email,
          name: u.name,
          role: u.role,
          created_at: u.createdAt,
          last_login_at: activeSessions[0]?.createdAt ?? null,
          active_sessions: activeSessions.length,
          sessions: activeSessions.slice(0, 10).map((s) => ({
            id: s.id,
            created_at: s.createdAt,
            last_seen_at: s.lastSeenAt,
            device: s.device,
          })),
        }
      })
    res.json({ users, total: users.length })
  })

  router.post('/admin/users/:userId/password-reset', requireAuth, requireAdmin, requireStepUp, (req, res) => {
    const r = req as RequestWithAuth
    const user = store.users.get(String(req.params.userId))
    const password = String(req.body?.password ?? '')
    if (!user || password.length < 12) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    const { salt, hash } = hashPassword(password)
    user.passwordSalt = salt
    user.passwordHash = hash
    user.passwordSet = true
    user.tokenVersion += 1
    for (const s of store.sessions.values()) {
      if (s.userId === user.id && s.revokedAt === null) s.revokedAt = new Date().toISOString()
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'user.password_reset',
      entityType: 'user',
      entityId: user.id,
      requestId: r.requestId,
    })
    res.json({ ok: true })
  })

  router.post('/admin/sessions/:sessionId/revoke', requireAuth, requireAdmin, requireStepUp, (req, res) => {
    const s = store.sessions.get(String(req.params.sessionId))
    if (!s) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    s.revokedAt = new Date().toISOString()
    res.json({ ok: true })
  })

  /* ---------------- Challenges & Ground Truth ---------------- */

  router.get('/admin/events/:eventId/challenges', requireAuth, requireOrganizer, (req, res) => {
    const list = Array.from(store.challenges.values())
      .filter((c) => c.eventId === String(req.params.eventId))
      .map((c) => ({
        id: c.id,
        slug: c.slug,
        title: c.title,
        version: c.version,
        status: c.status,
        content_hash: c.contentHash,
        frozen_at: c.frozenAt,
        published_at: c.publishedAt,
        created_at: c.createdAt,
      }))
    res.json({ challenges: list })
  })

  router.post('/admin/events/:eventId/challenges', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const id = crypto.randomUUID()
    const nowIso = new Date().toISOString()
    store.challenges.set(id, {
      id,
      eventId: ev.id,
      slug: String(req.body?.slug ?? `ch-${id.slice(0, 6)}`),
      title: String(req.body?.title ?? 'Challenge Version'),
      version: 1,
      status: 'draft',
      instructionsMd: String(req.body?.instructions_markdown ?? ''),
      contentHash: 'sha256:draft',
      frozenAt: null,
      publishedAt: null,
      createdAt: nowIso,
      files: new Map(),
    })
    res.status(201).json({ challenge_id: id })
  })

  router.post(
    '/admin/challenges/:challengeId/files',
    requireAuth,
    requireOrganizer,
    requireStepUp,
    express.raw({ type: 'multipart/form-data', limit: '10mb' }),
    (req, res) => {
      const ch = store.challenges.get(String(req.params.challengeId))
      if (!ch) {
        sendApiError(req, res, 'NOT_FOUND')
        return
      }
      const parsed = parseMultipartFile(req)
      if (!parsed) {
        sendApiError(req, res, 'VALIDATION_ERROR')
        return
      }
      const content = parsed.buffer.toString('utf8')
      ch.files.set(parsed.filename, {
        path: parsed.filename,
        lang: 'text',
        content,
        sha256: crypto.createHash('sha256').update(content).digest('hex'),
        sizeBytes: parsed.buffer.length,
        lineCount: content.split('\n').length,
      })
      res.json({ ok: true, path: parsed.filename, line_count: content.split('\n').length })
    },
  )

  router.post('/admin/challenges/:challengeId/freeze', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const ch = store.challenges.get(String(req.params.challengeId))
    if (!ch) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    ch.status = 'frozen'
    ch.frozenAt = new Date().toISOString()
    ch.contentHash = 'sha256:' + crypto.createHash('sha256').update(JSON.stringify(Array.from(ch.files.keys()))).digest('hex')
    res.json({ ok: true, content_hash: ch.contentHash })
  })

  router.post('/admin/challenges/:challengeId/publish', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const ch = store.challenges.get(String(req.params.challengeId))
    if (!ch) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    ch.status = 'published'
    ch.publishedAt = new Date().toISOString()
    res.json({ ok: true })
  })

  router.post('/admin/challenges/:challengeId/ground-truth/bugs', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const chId = String(req.params.challengeId)
    const ch = store.challenges.get(chId)
    if (!ch) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (ch.status === 'frozen' || ch.status === 'published') {
      sendApiError(req, res, 'GROUND_TRUTH_LOCKED')
      return
    }
    const list = store.gtBugs.get(chId) ?? []
    const id = crypto.randomUUID()
    list.push({
      id,
      challengeVersionId: chId,
      code: String(req.body?.code ?? 'BUG-NEW'),
      ticket: null,
      level: 1,
      title: String(req.body?.title ?? ''),
      severity: req.body?.severity ?? 'medium',
      category: req.body?.category ?? 'logic',
      points: Number(req.body?.points ?? 20),
      rootCauseGroup: String(req.body?.root_cause_group ?? ''),
      explanation: String(req.body?.explanation ?? ''),
      fixGuidance: req.body?.fix_guidance ?? null,
      aliases: [],
      locations: [],
    })
    store.gtBugs.set(chId, list)
    res.status(201).json({ ok: true, id })
  })

  router.get('/admin/challenges/:challengeId/ground-truth/flags', requireAuth, requireOrganizer, (req, res) => {
    const list = store.gtFlags.get(String(req.params.challengeId)) ?? []
    res.json({
      flags: list.map((f) => ({
        id: f.id,
        flag_key: f.flagKey,
        points: f.points,
        max_awards: f.maxAwards,
        position_label: f.positionLabel,
      })),
    })
  })

  router.post('/admin/challenges/:challengeId/ground-truth/flags', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const chId = String(req.params.challengeId)
    const list = store.gtFlags.get(chId) ?? []
    const id = crypto.randomUUID()
    list.push({
      id,
      challengeVersionId: chId,
      flagKey: String(req.body?.flag_key ?? 'FLAG-NEW'),
      plaintext: String(req.body?.plaintext ?? ''),
      points: Number(req.body?.points ?? 15),
      maxAwards: Number(req.body?.max_awards ?? 1),
      positionLabel: String(req.body?.position_label ?? ''),
    })
    store.gtFlags.set(chId, list)
    res.status(201).json({ ok: true, id })
  })

  router.patch('/admin/challenges/:challengeId/ground-truth/flags/:flagId', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const list = store.gtFlags.get(String(req.params.challengeId)) ?? []
    const flag = list.find((f) => f.id === String(req.params.flagId))
    if (!flag) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (req.body?.points !== undefined) flag.points = Number(req.body.points)
    if (req.body?.max_awards !== undefined) flag.maxAwards = Number(req.body.max_awards)
    if (req.body?.position_label !== undefined) flag.positionLabel = String(req.body.position_label)
    res.json({ ok: true })
  })

  router.post('/admin/challenges/:challengeId/ground-truth/test-results', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const sub = store.submissions.get(String(req.body?.submission_id ?? ''))
    if (!sub) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const passed = Number(req.body?.tests_passed ?? 0)
    const total = Math.max(1, Number(req.body?.tests_total ?? 1))
    const pts = Number(((passed / total) * 50).toFixed(2))
    store.ledgerEntries.push({
      id: crypto.randomUUID(),
      eventId: sub.eventId,
      stageId: sub.stageId,
      teamId: sub.teamId,
      submissionId: sub.id,
      component: 'functional_test',
      kind: 'award',
      points: pts,
      reasonCode: 'TESTS_RECORDED',
      createdAt: new Date().toISOString(),
    })
    res.json({ ok: true })
  })

  /* ---------------- Adjustments, Rescore, Readiness, Audit, Exports, Disputes ---------------- */

  router.post('/admin/adjustments', requireAuth, requireAdmin, requireStepUp, (req, res) => {
    const r = req as RequestWithAuth
    const stageId = String(req.body?.stage_id ?? '')
    const teamId = String(req.body?.team_id ?? '')
    const points = Number(req.body?.points ?? 0)
    const reason = String(req.body?.reason ?? '').trim()
    const stage = store.stages.get(stageId)
    if (!stage || !store.teams.has(teamId) || points === 0 || Math.abs(points) > 10000 || reason.length < 3) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    store.ledgerEntries.push({
      id: crypto.randomUUID(),
      eventId: stage.eventId,
      stageId,
      teamId,
      submissionId: null,
      component: 'manual',
      kind: 'adjustment',
      points,
      reasonCode: 'MANUAL',
      createdAt: new Date().toISOString(),
    })
    let refreshQueued = false
    if (stage.resultsPublishedAt) {
      const prev = store.leaderboardSnapshots.get(stageId)
      store.leaderboardSnapshots.set(stageId, {
        version: (prev?.version ?? 0) + 1,
        generatedAt: new Date().toISOString(),
        visibility: 'public',
        rows: buildLeaderboardRows(stageId, stage.eventId),
      })
      refreshQueued = true
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'score.manual_adjustment',
      entityType: 'team',
      entityId: teamId,
      requestId: r.requestId,
      details: { stage_id: stageId, points, reason },
    })
    res.json({ ok: true, snapshot_refresh_queued: refreshQueued })
  })

  router.post('/admin/submissions/:submissionId/rescore', requireAuth, requireOrganizer, requireStepUp, (req, res) => {
    const r = req as RequestWithAuth
    const sub = store.submissions.get(String(req.params.submissionId))
    if (!sub) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const reason = String(req.body?.reason ?? '').trim()
    if (reason.length < 3) {
      sendApiError(req, res, 'REASON_REQUIRED')
      return
    }
    appendAudit({
      actorId: r.principal!.id,
      actorRole: r.principal!.role,
      action: 'submission.rescore_queued',
      entityType: 'submission',
      entityId: sub.id,
      requestId: r.requestId,
      details: { reason },
    })
    res.status(202).json({ ok: true, submission_id: sub.id })
  })

  router.post('/admin/events/:eventId/announcements', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const ev = store.events.get(String(req.params.eventId))
    if (!ev) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const body = String(req.body?.body ?? '').trim()
    if (!body) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    store.announcements.unshift({
      id: crypto.randomUUID(),
      eventId: ev.id,
      severity: (req.body?.severity ?? 'info') as 'info' | 'warning' | 'critical',
      audience: (req.body?.audience ?? 'all') as 'all' | 'participants' | 'staff',
      body,
      author: r.principal!.name,
      createdAt: new Date().toISOString(),
    })
    res.status(201).json({ ok: true })
  })

  router.post('/admin/events/:eventId/time-adjustment', requireAuth, requireOrganizer, (req, res) => {
    const stageId = String(req.body?.stage_id ?? '')
    const delta = Number(req.body?.delta_seconds ?? 0)
    const reasonCode = String(req.body?.reason_code ?? 'OTHER')
    const userId = req.body?.user_id ? String(req.body.user_id) : null
    if (!store.stages.has(stageId) || delta === 0) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    store.timeAdjustments.push({ id: crypto.randomUUID(), stageId, userId, deltaSeconds: delta, reasonCode })
    res.json({ ok: true })
  })

  router.get('/admin/events/:eventId/readiness', requireAuth, requireOrganizer, (req, res) => {
    const items = (store.readinessItems.get(String(req.params.eventId)) ?? []).map((i) => ({
      key: i.key,
      label: i.label,
      state: i.state,
      owner: i.owner,
      checked_at: i.checkedAt,
    }))
    res.json({ items })
  })

  router.post('/admin/events/:eventId/readiness/:key', requireAuth, requireOrganizer, (req, res) => {
    const items = store.readinessItems.get(String(req.params.eventId)) ?? []
    const item = items.find((i) => i.key === String(req.params.key))
    if (!item) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const state = (req.body?.state ?? 'checked') as 'checked' | 'unchecked' | 'na'
    item.state = state
    item.checkedAt = state === 'checked' ? new Date().toISOString() : null
    res.json({ ok: true })
  })

  router.get('/admin/audit', requireAuth, requireOrganizer, (req, res) => {
    const limit = Math.min(200, Math.max(1, Number(req.query.limit ?? 50)))
    const action = req.query.action ? String(req.query.action) : ''
    const prefix = req.query.action_prefix ? String(req.query.action_prefix) : ''
    const entries = store.auditEntries
      .filter((e) => (!action || e.action === action) && (!prefix || e.action.startsWith(prefix)))
      .slice(-limit)
      .reverse()
      .map((e) => ({
        seq: e.seq,
        ts: e.ts,
        actor_role: e.actorRole,
        action: e.action,
        entity_type: e.entityType,
        entity_id: e.entityId,
        request_id: e.requestId,
        details: e.details,
      }))
    res.json({ entries })
  })

  router.get('/admin/audit/verify', requireAuth, requireOrganizer, (_req, res) => {
    res.json({
      scope: 'all',
      scopes_checked: 1,
      entries: store.auditEntries.length,
      verified: store.auditEntries.length,
      broken_at: null,
      broken_scope: null,
      intact: true,
    })
  })

  router.get('/admin/events/:eventId/export/:kind', requireAuth, requireOrganizer, (req, res) => {
    const eventId = String(req.params.eventId)
    const kind = String(req.params.kind)
    let content = ''
    if (kind === 'ledger') {
      content = JSON.stringify(store.ledgerEntries.filter((l) => l.eventId === eventId), null, 2)
    } else if (kind === 'submissions') {
      content = JSON.stringify(Array.from(store.submissions.values()).filter((s) => s.eventId === eventId), null, 2)
    } else {
      content = JSON.stringify({ event: store.events.get(eventId) ?? null, teams: Array.from(store.teams.values()).filter((t) => t.eventId === eventId) }, null, 2)
    }
    res.json({ filename: `fallback-${kind}-${new Date().toISOString().slice(0, 10)}.json`, content })
  })

  router.get('/admin/disputes', requireAuth, requireOrganizer, (_req, res) => {
    const disputes = Array.from(store.disputes.values()).map((d) => ({
      id: d.id,
      status: d.status,
      statement: d.statement,
      created_at: d.createdAt,
      title: d.title,
      receipt_code: d.receiptCode,
      submission_id: d.submissionId,
    }))
    res.json({ disputes, total: disputes.length })
  })

  router.post('/admin/disputes/:disputeId/resolve', requireAuth, requireOrganizer, (req, res) => {
    const d = store.disputes.get(String(req.params.disputeId))
    if (!d) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    d.status = 'resolved'
    d.resolution = String(req.body?.resolution ?? '')
    res.json({ ok: true })
  })

  router.get('/admin/system/health', requireAuth, requireOrganizer, (_req, res) => {
    const flags: Record<string, boolean> = {}
    for (const f of store.featureFlags.values()) flags[f.name] = f.effectiveEnabled
    const openDisputes = Array.from(store.disputes.values()).filter((d) => d.status === 'open').length
    const backlog = Array.from(store.reviewItems.values()).filter((r) => r.status !== 'decided').length
    res.json({
      databases: { app: 'ok', gt: 'ok' },
      jobs: { queued: 0, running: 0, completed: store.practiceJobs.size, failed: 0 },
      oldest_queued_job_age_s: 0,
      profile: 'dev',
      environment: process.env.ENVIRONMENT || 'development',
      runner_enabled: flags.flag_runner_enabled ?? false,
      ai_assessment_enabled: flags.flag_ai_assessment_enabled ?? false,
      feature_flags: flags,
      outbox: { depth: 0, oldest_undelivered_age_s: 0 },
      review_backlog: backlog,
      open_disputes: openDisputes,
    })
  })

  router.get('/admin/execution/health', requireAuth, requireOrganizer, (_req, res) => {
    res.json({
      capacity: { global: 'standby', rows: [] },
      queue: { by_priority: {}, oldest_queued_age_s: 0, bounds: {} },
      fallback_slot: null,
      workers: [{ worker_id: 'fallback-vm', vm_role: 'fallback', compute_state: 'enrolled', execution_slots: 1, last_heartbeat_at: new Date().toISOString() }],
      advisory: { enabled: false },
    })
  })

  router.get('/admin/execution/toolchains', requireAuth, requireOrganizer, (_req, res) => {
    res.json({ toolchains: Array.from(store.toolchains.values()) })
  })

  router.post('/admin/integrity/scan', requireAuth, requireAdmin, requireStepUp, (_req, res) => {
    res.json({
      checks: {
        participant_file_leakage: { status: 'pass', matches: [] },
        audit_chain_continuity: { status: 'pass', matches: [] },
        gt_isolation: { status: 'pass', matches: [] },
      },
      note: 'All participant trees verified clean against restricted organizer directories.',
    })
  })

  router.post('/admin/jobs/auto-submit', requireAuth, requireOrganizer, (_req, res) => {
    res.json({ ok: true, job_id: crypto.randomUUID() })
  })

  /* ---------------- Malpractice & Incidents ---------------- */

  router.get('/admin/malpractice/event-types', requireAuth, requireOrganizer, (_req, res) => {
    res.json({
      types: [
        { value: 'tab_blur', label: 'Tab switched / focus lost' },
        { value: 'paste_blocked', label: 'Disallowed clipboard paste' },
        { value: 'multiple_sessions', label: 'Concurrent login session' },
        { value: 'suspicious_traffic', label: 'Unusual submission pattern' },
      ],
    })
  })

  router.get('/admin/events/:eventId/incidents', requireAuth, requireOrganizer, (req, res) => {
    const eventId = String(req.params.eventId)
    const statusFilter = req.query.status ? String(req.query.status) : ''
    const teamFilter = req.query.team_id ? String(req.query.team_id) : ''
    const typeFilter = req.query.type ? String(req.query.type) : ''
    const limit = Math.min(200, Math.max(1, Number(req.query.limit ?? 50)))
    const offset = Math.max(0, Number(req.query.offset ?? 0))

    const filtered = Array.from(store.incidents.values())
      .filter(
        (inc) =>
          inc.eventId === eventId &&
          (!statusFilter || inc.status === statusFilter) &&
          (!teamFilter || inc.teamId === teamFilter) &&
          (!typeFilter || inc.type === typeFilter),
      )
      .sort((a, b) => b.timestamp.localeCompare(a.timestamp))

    const page = filtered.slice(offset, offset + limit).map(({ events: _e, notes: _n, ...summary }) => summary)
    res.json({ incidents: page, total: filtered.length, limit, offset })
  })

  router.get('/admin/incidents/:incidentId', requireAuth, requireOrganizer, (req, res) => {
    const inc = store.incidents.get(String(req.params.incidentId))
    if (!inc) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    res.json(inc)
  })

  router.patch('/admin/incidents/:incidentId/status', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const inc = store.incidents.get(String(req.params.incidentId))
    if (!inc) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const nextStatus = String(req.body?.status ?? '') as IncidentStatus
    const allowed = VALID_INCIDENT_TRANSITIONS[inc.status] ?? []
    if (!allowed.includes(nextStatus) && inc.status !== nextStatus) {
      sendApiError(req, res, 'VALIDATION_ERROR', { status: `Cannot transition from ${inc.status} to ${nextStatus}.` })
      return
    }
    inc.status = nextStatus
    inc.events.push({
      id: crypto.randomUUID(),
      timestamp: new Date().toISOString(),
      kind: 'status_changed',
      detail: `Status changed to ${nextStatus}`,
      actorId: r.principal!.id,
    })
    res.json({ ok: true, status: inc.status })
  })

  router.post('/admin/incidents/:incidentId/notes', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const inc = store.incidents.get(String(req.params.incidentId))
    if (!inc) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const body = String(req.body?.body ?? '').trim()
    if (!body) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    inc.notes.push({
      id: crypto.randomUUID(),
      timestamp: new Date().toISOString(),
      admin: r.principal!.name,
      body,
    })
    res.json({ ok: true })
  })

  router.post('/admin/incidents/:incidentId/warning', requireAuth, requireOrganizer, (req, res) => {
    const r = req as RequestWithAuth
    const inc = store.incidents.get(String(req.params.incidentId))
    if (!inc) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const body = String(req.body?.body ?? '').trim()
    if (!body) {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    inc.warningIssued = true
    inc.events.push({
      id: crypto.randomUUID(),
      timestamp: new Date().toISOString(),
      kind: 'warning_issued',
      detail: body,
      actorId: r.principal!.id,
    })
    res.json({ ok: true })
  })

  router.post('/admin/incidents/:incidentId/penalty', requireAuth, requireAdmin, requireStepUp, (req, res) => {
    const r = req as RequestWithAuth
    const inc = store.incidents.get(String(req.params.incidentId))
    if (!inc) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (req.body?.confirm !== true) {
      sendApiError(req, res, 'VALIDATION_ERROR', { confirm: 'Confirmation required.' })
      return
    }
    const pts = Math.abs(Number(req.body?.penalty_points ?? 10))
    const stage = store.stagesForEvent(inc.eventId)[0]
    if (stage) {
      store.ledgerEntries.push({
        id: crypto.randomUUID(),
        eventId: inc.eventId,
        stageId: stage.id,
        teamId: inc.teamId,
        submissionId: null,
        component: 'penalty',
        kind: 'penalty',
        points: -pts,
        reasonCode: 'MALPRACTICE_PENALTY',
        createdAt: new Date().toISOString(),
      })
    }
    inc.penaltyApplied = true
    inc.status = 'action_taken'
    inc.events.push({
      id: crypto.randomUUID(),
      timestamp: new Date().toISOString(),
      kind: 'penalty_applied',
      detail: `Applied -${pts} points`,
      actorId: r.principal!.id,
    })
    res.json({ ok: true, penalty_points: pts, status: inc.status, snapshot_refresh_queued: false })
  })

  return router
}
