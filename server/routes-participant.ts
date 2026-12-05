import crypto from 'node:crypto'
import express from 'express'
import rateLimit from 'express-rate-limit'
import { store } from './store.js'
import { appendAudit, requireAuth, requireRulesAccepted, sendApiError } from './auth.js'
import type { RequestWithAuth } from './auth.js'
import type { LevelNode, LevelStatus, SubmissionRecord, WorkspaceRecord } from './types.js'

// Broadcast helper injected by server.ts when WebSocket subscribers connect
let wsNotifyFn: ((workspaceId: string, frame: { workspace_id: string; revision: number; state_hash: string }) => void) | null = null
export function registerWorkspaceNotifier(
  fn: (workspaceId: string, frame: { workspace_id: string; revision: number; state_hash: string }) => void,
): void {
  wsNotifyFn = fn
}

export function parseMultipartFile(req: express.Request): { filename: string; buffer: Buffer } | null {
  const ct = String(req.headers['content-type'] || '')
  const match = ct.match(/boundary=(?:"([^"]+)"|([^;\s]+))/i)
  if (!match) return null
  // Explicit type rejection: tampered request bodies that arrive as arrays or
  // strings must never reach the buffer parsing below.
  const body = req.body
  if (Array.isArray(body)) return null
  if (!Buffer.isBuffer(body)) return null
  const raw = body
  const boundary = match[1] || match[2]
  const delim = Buffer.from(`--${boundary}`)
  let idx = raw.indexOf(delim)
  while (idx !== -1) {
    const start = idx + delim.length
    const nextIdx = raw.indexOf(delim, start)
    if (nextIdx === -1) break
    let part = raw.subarray(start, nextIdx)
    if (part.subarray(0, 2).equals(Buffer.from('\r\n'))) part = part.subarray(2)
    if (part.subarray(part.length - 2).equals(Buffer.from('\r\n'))) part = part.subarray(0, part.length - 2)
    const headerEnd = part.indexOf('\r\n\r\n')
    if (headerEnd !== -1) {
      const headersText = part.subarray(0, headerEnd).toString('utf8')
      const fnMatch = headersText.match(/filename="([^"]+)"/i)
      if (fnMatch) {
        return {
          filename: fnMatch[1],
          buffer: part.subarray(headerEnd + 4),
        }
      }
    }
    idx = nextIdx
  }
  return null
}

function safeRepoPath(rawPath: string | undefined | null): string | null {
  if (!rawPath || typeof rawPath !== 'string') return null
  if (rawPath.includes('\0') || rawPath.startsWith('/')) return null
  const segments = rawPath.split('/')
  const decoded: string[] = []
  for (const seg of segments) {
    let d: string
    try {
      d = decodeURIComponent(seg)
    } catch {
      return null
    }
    if (!d || d === '..' || d === '.' || d.includes('\\') || d.includes('\0')) return null
    decoded.push(d)
  }
  return decoded.join('/')
}

function serializeFilesHash(files: Record<string, { content: string; mode: string }>): string {
  const sorted: Record<string, { content: string; mode: string }> = {}
  for (const key of Object.keys(files).sort()) {
    sorted[key] = files[key]
  }
  const canonical = JSON.stringify({ files: sorted })
  return crypto.createHash('sha256').update(canonical).digest('hex')
}

function getOrCreateTeamWorkspace(teamId: string, eventId: string, levelNo: number): WorkspaceRecord {
  for (const ws of store.workspaces.values()) {
    if (ws.teamId === teamId && ws.levelNo === levelNo) return ws
  }
  const team = store.teams.get(teamId)
  const challenge = team?.repoChoice ? store.challenges.get(team.repoChoice.challengeVersionId) : undefined
  const files: Record<string, { content: string; mode: string }> = {}
  if (challenge) {
    for (const [p, entry] of challenge.files.entries()) {
      files[p] = { content: entry.content, mode: '100644' }
    }
  }
  const stage = store.levelStage(eventId, levelNo)
  const ws: WorkspaceRecord = {
    workspaceId: crypto.randomUUID(),
    eventId,
    teamId,
    levelNo,
    status: 'open',
    revision: 0,
    snapshotRevision: 0,
    writeEpoch: 1,
    authVersion: 1,
    stateHash: serializeFilesHash(files),
    files,
    deadline: stage ? store.effectiveEnd(stage, null) : null,
    baseCommit: challenge?.contentHash ?? 'base',
    revisions: [],
    receipts: new Map(),
  }
  store.workspaces.set(ws.workspaceId, ws)
  return ws
}

export function createParticipantRouter() {
  const router = express.Router()
  const participantLimiter = rateLimit({ windowMs: 15 * 60 * 1000, limit: 3000, standardHeaders: 'draft-8', legacyHeaders: false })
  router.use(participantLimiter)

  function getMemberContext(req: express.Request, res: express.Response) {
    const r = req as RequestWithAuth
    const p = r.principal!
    const ev = store.activeEvent()
    const team = store.teamForUser(p.id, ev?.id)
    if (!ev || !team) {
      sendApiError(req, res, 'AUTH_FORBIDDEN', {}, 'You are not assigned to a team for this event.')
      return null
    }
    return { p, ev, team }
  }

  function teammateView(eventId: string, teamId: string) {
    const team = store.teams.get(teamId)
    if (!team) return []
    return team.members.map((m) => {
      const u = store.users.get(m.userId)
      const ptr = store.initParticipantFlow(eventId, m.userId)
      return {
        id: m.userId,
        name: u?.name ?? 'Participant',
        is_lead: m.isLead,
        levels: {
          '1': ptr.levels[1]?.status ?? 'locked',
          '2': ptr.levels[2]?.status ?? 'locked',
          '3': ptr.levels[3]?.status ?? 'locked',
          '4': ptr.levels[4]?.status ?? 'locked',
        },
        pointer: { level_no: ptr.pointerLevel, node: ptr.pointerNode },
      }
    })
  }

  /* ---------------- 4-level participant flow ---------------- */

  router.get('/levels', requireAuth, requireRulesAccepted, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const ptr = store.initParticipantFlow(ev.id, p.id)
    const levelStages = store.stagesForEvent(ev.id).filter((s) => s.kind === 'level')

    const levels = levelStages.map((s) => {
      const gate = store.computeGate(ev.id, p.id, team.id, s.ordinal)
      return {
        level_no: s.ordinal,
        name: s.name,
        stage_id: s.id,
        status: s.status,
        starts_at: s.startsAt,
        ends_at: s.endsAt,
        ends_at_effective: store.effectiveEnd(s, p.id),
        grace_seconds: s.graceSeconds,
        max_points: typeof s.config?.max_points === 'number' ? s.config.max_points : null,
        gate_allowed: gate.allowed,
        gate_reason: gate.reason,
        participant_status: ptr.levels[s.ordinal]?.status ?? 'locked',
      }
    })
    res.json({
      levels,
      pointer: { level_no: ptr.pointerLevel, node: ptr.pointerNode },
    })
  })

  router.get('/levels/:levelNo/gate', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.params.levelNo)
    if (!Number.isInteger(levelNo) || levelNo < 1 || levelNo > 4) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const gate = store.computeGate(ctx.ev.id, ctx.p.id, ctx.team.id, levelNo)
    res.json(gate)
  })

  router.get('/levels/:levelNo/content', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.params.levelNo)
    if (!Number.isInteger(levelNo) || levelNo < 1 || levelNo > 4) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const ptr = store.initParticipantFlow(ev.id, p.id)
    const stage = store.levelStage(ev.id, levelNo)
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const gate = store.computeGate(ev.id, p.id, team.id, levelNo)
    const choice = team.repoChoice
    const challenge = choice ? store.challenges.get(choice.challengeVersionId) : undefined
    const isLead = team.members.some((m) => m.userId === p.id && m.isLead)
    const options = (store.repoOptions.get(ev.id) ?? []).map((o) => ({
      option_key: o.optionKey,
      label: o.label,
      description: o.description,
    }))

    res.json({
      level_no: levelNo,
      stage_id: stage.id,
      stage_status: stage.status,
      gate,
      explain_markdown: stage.config?.explain_md ?? '',
      instructions_markdown: challenge?.instructionsMd ?? null,
      title: stage.config?.explain_title ?? stage.name,
      starts_at: stage.startsAt,
      ends_at_effective: store.effectiveEnd(stage, p.id),
      grace_seconds: stage.graceSeconds,
      repo_option: choice && challenge ? { option_key: choice.optionKey, title: challenge.title } : null,
      pointer: { level_no: ptr.pointerLevel, node: ptr.pointerNode },
      is_lead: isLead,
      repo_options: options,
    })
  })

  router.get('/levels/:levelNo/workspace', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.params.levelNo)
    if (!Number.isInteger(levelNo) || levelNo < 1 || levelNo > 4) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const ptr = store.initParticipantFlow(ev.id, p.id)
    const gate = store.computeGate(ev.id, p.id, team.id, levelNo)
    if (!gate.allowed) {
      sendApiError(req, res, team.repoChoice ? 'LEVEL_NOT_OPEN' : 'REPO_NOT_LOCKED', {}, gate.reason)
      return
    }
    if (ptr.pointerLevel !== levelNo) {
      sendApiError(
        req,
        res,
        ptr.pointerLevel > levelNo ? 'LEVEL_ALREADY_SUBMITTED' : 'LEVEL_NOT_OPEN',
        {},
        'Your current node is another level.',
      )
      return
    }
    if (ptr.pointerNode === 'explain') {
      ptr.pointerNode = 'exec'
      ptr.levels[levelNo] = { ...ptr.levels[levelNo], status: 'in_progress' }
    } else if (ptr.pointerNode === 'done') {
      sendApiError(req, res, 'LEVEL_ALREADY_SUBMITTED')
      return
    }
    if (!team.repoChoice) {
      sendApiError(req, res, 'REPO_NOT_LOCKED')
      return
    }
    const challenge = store.challenges.get(team.repoChoice.challengeVersionId)
    if (!challenge) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const stage = store.levelStage(ev.id, levelNo)!
    const draftKey = `${ev.id}:${p.id}:${levelNo}`
    const draft = store.levelDrafts.get(draftKey) ?? { payload: {}, version: 0, updatedAt: null }
    const files = Array.from(challenge.files.values())
      .sort((a, b) => a.path.localeCompare(b.path))
      .map((f) => ({
        path: f.path,
        lang: f.lang,
        size_bytes: f.sizeBytes,
        line_count: f.lineCount,
      }))

    res.json({
      level_no: levelNo,
      stage_id: stage.id,
      editable: levelNo >= 3,
      repo_option: { option_key: team.repoChoice.optionKey, title: challenge.title },
      challenge_id: challenge.id,
      workspace_brief_md: levelNo >= 3 ? stage.config?.workspace_brief_md ?? null : null,
      files,
      draft: {
        payload: draft.payload,
        version: draft.version,
        updated_at: draft.updatedAt,
      },
      ends_at_effective: store.effectiveEnd(stage, p.id),
      grace_seconds: stage.graceSeconds,
      limits: {
        max_span: stage.config?.max_span ?? 25,
        max_flags: stage.config?.max_flags_per_level ?? 12,
        max_locations: levelNo === 2 ? 5 : 1,
      },
    })
  })

  router.get('/levels/:levelNo/draft', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.params.levelNo)
    if (!Number.isInteger(levelNo) || levelNo < 1 || levelNo > 4) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const draft = store.levelDrafts.get(`${ctx.ev.id}:${ctx.p.id}:${levelNo}`)
    res.json(
      draft
        ? { payload: draft.payload, version: draft.version, updated_at: draft.updatedAt }
        : { payload: {}, version: 0, updated_at: null },
    )
  })

  router.put('/levels/:levelNo/draft', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.params.levelNo)
    if (!Number.isInteger(levelNo) || levelNo < 1 || levelNo > 4) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev } = ctx
    const ptr = store.initParticipantFlow(ev.id, p.id)
    if (ptr.pointerLevel !== levelNo) {
      sendApiError(
        req,
        res,
        ptr.pointerLevel > levelNo ? 'LEVEL_ALREADY_SUBMITTED' : 'LEVEL_NOT_OPEN',
        {},
        'Drafts are only accepted for your current level.',
      )
      return
    }
    const stage = store.levelStage(ev.id, levelNo)
    if (!stage || ['ended', 'evaluating', 'released', 'final'].includes(stage.status)) {
      sendApiError(req, res, 'ROUND_ENDED', {}, 'The level window is closed; drafts are read-only.')
      return
    }
    const key = `${ev.id}:${p.id}:${levelNo}`
    const existing = store.levelDrafts.get(key)
    const reqVersion = req.body?.version
    if (existing && reqVersion !== undefined && reqVersion !== null && Number(reqVersion) !== existing.version) {
      sendApiError(req, res, 'DRAFT_VERSION_CONFLICT')
      return
    }
    const nextVersion = existing ? existing.version + 1 : 1
    store.levelDrafts.set(key, {
      payload: (req.body?.payload as Record<string, any>) ?? {},
      version: nextVersion,
      updatedAt: new Date().toISOString(),
    })
    res.json({ version: nextVersion })
  })

  router.post('/levels/:levelNo/submit', requireAuth, requireRulesAccepted, (req, res) => {
    const r = req as RequestWithAuth
    const levelNo = Number(req.params.levelNo)
    if (!Number.isInteger(levelNo) || levelNo < 1 || levelNo > 4) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const subFlag = store.featureFlags.get('flag_submissions_enabled')
    if (subFlag && !subFlag.effectiveEnabled) {
      sendApiError(req, res, 'SUBMISSIONS_DISABLED')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const idemKey = String(req.headers['idempotency-key'] || '').trim()
    if (idemKey) {
      const prior = store.idempotencySubmissions.get(`${p.id}:${levelNo}:${idemKey}`)
      if (prior) {
        res.status(202).json({
          submission_id: prior.id,
          receipt_code: prior.receiptCode,
          received_at: prior.receivedAt,
          status: prior.status,
          replay: true,
          level_no: levelNo,
        })
        return
      }
    }

    const stage = store.levelStage(ev.id, levelNo)
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (stage.status === 'paused') {
      sendApiError(req, res, 'ROUND_PAUSED')
      return
    }
    if (stage.status !== 'active') {
      sendApiError(req, res, 'ROUND_NOT_ACTIVE')
      return
    }
    const ptr = store.initParticipantFlow(ev.id, p.id)
    if (ptr.levels[levelNo]?.status === 'submitted' || ptr.levels[levelNo]?.status === 'auto_submitted') {
      sendApiError(req, res, 'LEVEL_ALREADY_SUBMITTED')
      return
    }
    const flags = Array.isArray(req.body?.flags) ? req.body.flags : []
    const confirmEmpty = Boolean(req.body?.confirm_empty)
    const artifactId = req.body?.artifact_id ? String(req.body.artifact_id) : null
    const computeDiff = Boolean(req.body?.compute_diff)

    if (levelNo <= 2 && flags.length === 0 && !confirmEmpty) {
      sendApiError(req, res, 'VALIDATION_ERROR', { flags: 'Submit at least one flag or confirm empty submission.' })
      return
    }
    if (levelNo >= 3 && !artifactId && !computeDiff) {
      sendApiError(req, res, 'ARTIFACT_REQUIRED')
      return
    }

    const challengeId = team.repoChoice?.challengeVersionId ?? null
    const nowIso = new Date().toISOString()
    let primarySubmission: SubmissionRecord | null = null

    if (levelNo <= 2) {
      const reports = flags.length > 0 ? flags : [{ title: 'Empty level submission', category: 'other', description: 'No bugs flagged.', locations: [] }]
      const gtList = challengeId ? (store.gtBugs.get(challengeId) ?? []).filter((b) => b.level === levelNo) : []
      for (const f of reports) {
        const locs = Array.isArray(f.locations) ? f.locations : []
        const firstLoc = locs[0] ?? {}
        const subId = crypto.randomUUID()
        const receiptCode = `FB-L${levelNo}-${crypto.randomBytes(3).toString('hex').toUpperCase()}`

        // Deterministic evaluation against isolated GT catalog
        const matched = gtList.find((b) =>
          b.locations.some(
            (gl) =>
              gl.filePath === firstLoc.file_path &&
              Math.abs(gl.lineStart - Number(firstLoc.line_start ?? -999)) <= 5,
          ),
        )
        const sub: SubmissionRecord = {
          id: subId,
          eventId: ev.id,
          stageId: stage.id,
          challengeVersionId: challengeId,
          teamId: team.id,
          authorId: p.id,
          levelNo,
          kind: 'bug_report',
          title: String(f.title || `Level ${levelNo} finding`),
          filePath: firstLoc.file_path ?? null,
          lineStart: firstLoc.line_start ?? null,
          lineEnd: firstLoc.line_end ?? null,
          category: f.category ?? null,
          flagCode: null,
          receiptCode,
          receivedAt: nowIso,
          status: flags.length === 0 ? 'auto_rejected' : matched ? 'matched' : 'queued_review',
          matchedBugCode: matched ? matched.code : null,
          points: matched ? matched.points : 0,
          payload: { ...f, level_no: levelNo },
          idempotencyKey: idemKey || null,
        }
        store.submissions.set(sub.id, sub)
        if (!primarySubmission) primarySubmission = sub
        if (matched) {
          store.ledgerEntries.push({
            id: crypto.randomUUID(),
            eventId: ev.id,
            stageId: stage.id,
            teamId: team.id,
            submissionId: sub.id,
            component: 'bug_hunt',
            kind: 'award',
            points: matched.points,
            reasonCode: `MATCHED_${matched.code}`,
            createdAt: nowIso,
          })
        } else if (flags.length > 0) {
          const riId = crypto.randomUUID()
          store.reviewItems.set(riId, {
            id: riId,
            submissionId: sub.id,
            eventId: ev.id,
            stageId: stage.id,
            teamId: team.id,
            priority: 1,
            status: 'open',
            claimedBy: null,
            claimedAt: null,
            decision: null,
            awardedPoints: null,
            notes: null,
          })
        }
      }
    } else {
      const subId = crypto.randomUUID()
      const receiptCode = `FB-L${levelNo}-${crypto.randomBytes(3).toString('hex').toUpperCase()}`
      const sub: SubmissionRecord = {
        id: subId,
        eventId: ev.id,
        stageId: stage.id,
        challengeVersionId: challengeId,
        teamId: team.id,
        authorId: p.id,
        levelNo,
        kind: 'bug_report',
        title: `Level ${levelNo} repair package`,
        filePath: null,
        lineStart: null,
        lineEnd: null,
        category: 'other',
        flagCode: null,
        receiptCode,
        receivedAt: nowIso,
        status: 'queued_review',
        matchedBugCode: null,
        points: 0,
        payload: { artifact_id: artifactId, compute_diff: computeDiff, level_no: levelNo },
        idempotencyKey: idemKey || null,
      }
      store.submissions.set(sub.id, sub)
      primarySubmission = sub
      const riId = crypto.randomUUID()
      store.reviewItems.set(riId, {
        id: riId,
        submissionId: sub.id,
        eventId: ev.id,
        stageId: stage.id,
        teamId: team.id,
        priority: 2,
        status: 'open',
        claimedBy: null,
        claimedAt: null,
        decision: null,
        awardedPoints: null,
        notes: null,
      })
      for (const ws of store.workspaces.values()) {
        if (ws.teamId === team.id && ws.levelNo === levelNo) ws.status = 'frozen'
      }
    }

    ptr.levels[levelNo] = {
      status: 'submitted',
      submissionId: primarySubmission!.id,
      submittedAt: nowIso,
    }
    if (levelNo >= 4) {
      ptr.pointerLevel = 4
      ptr.pointerNode = 'done'
    } else {
      ptr.pointerLevel = levelNo + 1
      ptr.pointerNode = 'explain'
      if (ptr.levels[levelNo + 1]?.status === 'locked') {
        ptr.levels[levelNo + 1].status = 'available'
      }
    }

    if (idemKey) {
      store.idempotencySubmissions.set(`${p.id}:${levelNo}:${idemKey}`, primarySubmission!)
    }

    appendAudit({
      actorId: p.id,
      actorRole: p.role,
      action: 'level.submitted',
      entityType: 'submission',
      entityId: primarySubmission!.id,
      requestId: r.requestId,
      details: { level_no: levelNo, team_id: team.id },
    })

    res.status(202).json({
      submission_id: primarySubmission!.id,
      receipt_code: primarySubmission!.receiptCode,
      received_at: primarySubmission!.receivedAt,
      status: 'queued',
      replay: false,
      level_no: levelNo,
    })
  })

  router.post('/levels/:levelNo/recover', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.params.levelNo)
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const ptr = store.initParticipantFlow(ctx.ev.id, ctx.p.id)
    if (ptr.levels[levelNo]?.status !== 'missed') {
      sendApiError(req, res, 'VALIDATION_ERROR', { status: 'Only a level recorded as missed can be recovered.' })
      return
    }
    ptr.levels[levelNo].status = 'available'
    ptr.pointerLevel = levelNo
    ptr.pointerNode = 'explain'
    res.json({ ok: true, level_no: levelNo, status: 'available' })
  })

  router.get('/progress', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const ptr = store.initParticipantFlow(ev.id, p.id)
    const levels = [1, 2, 3, 4].map((n) => ({
      level_no: n,
      status: ptr.levels[n]?.status ?? 'locked',
      gate: store.computeGate(ev.id, p.id, team.id, n),
    }))
    const teammates = teammateView(ev.id, team.id).map((m) => ({
      name: m.name,
      levels: m.levels,
    }))
    const challenge = team.repoChoice ? store.challenges.get(team.repoChoice.challengeVersionId) : undefined
    res.json({
      pointer: { level_no: ptr.pointerLevel, node: ptr.pointerNode },
      levels,
      teammates,
      repo_option: team.repoChoice && challenge ? { option_key: team.repoChoice.optionKey, title: challenge.title } : null,
    })
  })

  router.get('/team', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const isLead = team.members.some((m) => m.userId === p.id && m.isLead)
    const challenge = team.repoChoice ? store.challenges.get(team.repoChoice.challengeVersionId) : undefined
    res.json({
      team_id: team.id,
      team_name: team.name,
      event_id: ev.id,
      is_lead: isLead,
      repo_option:
        team.repoChoice && challenge
          ? {
              option_key: team.repoChoice.optionKey,
              challenge_version_id: team.repoChoice.challengeVersionId,
              locked_at: team.repoChoice.lockedAt,
              lock_source: team.repoChoice.lockSource,
              idempotency_key: team.repoChoice.idempotencyKey,
              locked_by_name: team.repoChoice.lockedByName,
              title: challenge.title,
              slug: challenge.slug,
            }
          : null,
      members: teammateView(ev.id, team.id),
    })
  })

  router.get('/team/score', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { ev, team } = ctx
    const levelStages = store.stagesForEvent(ev.id).filter((s) => s.kind === 'level')
    let anyReleased = false
    let releasedTotal = 0

    const levels = levelStages.map((s) => {
      const released = Boolean(s.resultsPublishedAt) && ['released', 'final'].includes(s.status)
      if (!released) {
        return {
          level_no: s.ordinal,
          name: s.name,
          components: {},
          total: 0,
          points: 0,
          score: 0,
          max_points: s.config?.max_points ?? null,
          evaluation_status: 'not_released',
        }
      }
      anyReleased = true
      const rows = store.ledgerEntries.filter((l) => l.stageId === s.id && l.teamId === team.id)
      const components: Record<string, number> = {}
      let pts = 0
      for (const l of rows) {
        pts += l.points
        components[l.component] = (components[l.component] ?? 0) + l.points
      }
      releasedTotal += pts
      return {
        level_no: s.ordinal,
        name: s.name,
        components,
        total: pts,
        points: pts,
        score: pts,
        max_points: s.config?.max_points ?? null,
        evaluation_status: 'complete',
      }
    })

    res.json({
      team_id: team.id,
      levels,
      total: anyReleased ? releasedTotal : null,
      points: anyReleased ? releasedTotal : null,
      released: anyReleased,
      released_total: anyReleased ? releasedTotal : null,
    })
  })

  router.post('/team/repo-lock', requireAuth, requireRulesAccepted, (req, res) => {
    const r = req as RequestWithAuth
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const optionKey = String(req.body?.option ?? '').trim()
    const confirm = req.body?.confirm
    const idemKey = String(req.headers['idempotency-key'] || '').trim()

    if (confirm !== true) {
      sendApiError(req, res, 'VALIDATION_ERROR', { confirm: 'The irreversible-lock acknowledgement is required.' })
      return
    }
    const isLead = team.members.some((m) => m.userId === p.id && m.isLead)
    if (!isLead) {
      sendApiError(req, res, 'AUTH_FORBIDDEN', {}, 'Only the team lead can lock the repository option.')
      return
    }
    if (team.repoChoice) {
      const ch = store.challenges.get(team.repoChoice.challengeVersionId)
      if (idemKey && team.repoChoice.idempotencyKey === idemKey) {
        if (team.repoChoice.optionKey !== optionKey) {
          sendApiError(req, res, 'IDEMPOTENCY_CONFLICT')
          return
        }
        res.json({
          option: team.repoChoice.optionKey,
          title: ch?.title ?? '',
          locked_at: team.repoChoice.lockedAt,
          locked_by: team.repoChoice.lockedByName,
          replay: true,
        })
        return
      }
      sendApiError(req, res, 'REPO_ALREADY_LOCKED', { option: team.repoChoice.optionKey })
      return
    }

    const opt = (store.repoOptions.get(ev.id) ?? []).find((o) => o.optionKey === optionKey)
    if (!opt) {
      sendApiError(req, res, 'VALIDATION_ERROR', { option: 'Unknown repository option.' })
      return
    }
    const ch = store.challenges.get(opt.challengeVersionId)!
    const nowIso = new Date().toISOString()
    team.repoChoice = {
      optionKey: opt.optionKey,
      challengeVersionId: opt.challengeVersionId,
      lockedAt: nowIso,
      lockSource: 'lead',
      idempotencyKey: idemKey || crypto.randomUUID(),
      lockedByUserId: p.id,
      lockedByName: p.name,
    }
    for (const m of team.members) {
      const mp = store.initParticipantFlow(ev.id, m.userId)
      if (mp.levels[1].status === 'locked') mp.levels[1].status = 'available'
    }
    appendAudit({
      actorId: p.id,
      actorRole: p.role,
      action: 'repo.locked',
      entityType: 'team',
      entityId: team.id,
      requestId: r.requestId,
      details: { option: opt.optionKey, challenge_version_id: opt.challengeVersionId },
    })
    res.json({
      option: opt.optionKey,
      title: ch.title,
      locked_at: nowIso,
      locked_by: p.name,
      replay: false,
    })
  })

  router.get(/^\/repo\/files\/(.+)$/, requireAuth, requireRulesAccepted, (req, res) => {
    const rawPath = (req.params as Record<string, string>)[0]
    const cleanPath = safeRepoPath(rawPath)
    if (!cleanPath) {
      sendApiError(req, res, 'PATH_INVALID')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const ptr = store.initParticipantFlow(ev.id, p.id)
    const levelNo = req.query.level ? Number(req.query.level) : ptr.pointerLevel
    if (!team.repoChoice) {
      sendApiError(req, res, 'REPO_NOT_LOCKED')
      return
    }
    const stage = store.levelStage(ev.id, levelNo)
    if (!stage || stage.status !== 'active') {
      sendApiError(req, res, 'KEY_NOT_AVAILABLE', {}, 'Challenge content is not available yet.')
      return
    }
    const ch = store.challenges.get(team.repoChoice.challengeVersionId)
    const file = ch?.files.get(cleanPath)
    if (!file) {
      sendApiError(req, res, 'FILE_NOT_FOUND')
      return
    }
    res.json({
      path: file.path,
      lang: file.lang,
      content: file.content,
      line_count: file.lineCount,
      sha256: file.sha256,
      level_no: levelNo,
      editable: levelNo >= 3,
    })
  })

  router.post(
    '/uploads',
    requireAuth,
    requireRulesAccepted,
    express.raw({ type: 'multipart/form-data', limit: '10mb' }),
    (req, res) => {
      const ctx = getMemberContext(req, res)
      if (!ctx) return
      const levelNo = Number(req.query.level ?? 3)
      const parsed = parseMultipartFile(req)
      if (!parsed) {
        sendApiError(req, res, 'ARTIFACT_INVALID', {}, 'Expected multipart file upload.')
        return
      }
      const ext = parsed.filename.split('.').pop()?.toLowerCase() ?? 'patch'
      const kind = ext === 'zip' ? 'zip' : ext === 'diff' ? 'diff' : 'patch'
      const id = crypto.randomUUID()
      const sha256 = crypto.createHash('sha256').update(parsed.buffer).digest('hex')
      store.artifacts.set(id, {
        id,
        teamId: ctx.team.id,
        authorId: ctx.p.id,
        levelNo,
        kind,
        filename: parsed.filename,
        sha256,
        sizeBytes: parsed.buffer.length,
        entryCount: kind === 'zip' ? 1 : null,
        status: 'stored',
        content: parsed.buffer,
        createdAt: new Date().toISOString(),
      })
      res.status(201).json({
        artifact_id: id,
        kind,
        filename: parsed.filename,
        sha256,
        size_bytes: parsed.buffer.length,
        entry_count: kind === 'zip' ? 1 : null,
        level_no: levelNo,
        status: 'stored',
      })
    },
  )

  /* ---------------- classic assignments / submissions / results / leaderboard ---------------- */

  router.get('/assignments', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const p = r.principal!
    const ev = store.activeEvent()
    if (!ev) {
      res.json({ assignments: [], message: 'No challenge assigned yet.' })
      return
    }
    const stage = store.stagesForEvent(ev.id).find((s) => s.kind !== 'level') ?? store.stagesForEvent(ev.id)[0]
    if (!stage) {
      res.json({ assignments: [], message: 'No stage configured.' })
      return
    }
    const team = store.teamForUser(p.id, ev.id)
    const ch = team?.repoChoice
      ? store.challenges.get(team.repoChoice.challengeVersionId)
      : Array.from(store.challenges.values()).find((c) => c.eventId === ev.id && c.status === 'published')
    if (!ch) {
      res.json({ assignments: [], message: 'No challenge assigned yet.' })
      return
    }
    const files = Array.from(ch.files.values())
      .sort((a, b) => a.path.localeCompare(b.path))
      .map((f) => ({ path: f.path, lang: f.lang, size_bytes: f.sizeBytes, line_count: f.lineCount }))
    res.json({
      assignments: [
        {
          challenge_id: ch.id,
          slug: ch.slug,
          title: ch.title,
          version: ch.version,
          instructions_markdown: ch.instructionsMd,
          repo_url: null,
          codespace_url: null,
          stage_id: stage.id,
          stage_status: stage.status,
          files,
        },
      ],
    })
  })

  router.get('/challenges/:challengeId/files/content', requireAuth, requireRulesAccepted, (req, res) => {
    const ch = store.challenges.get(String(req.params.challengeId))
    const cleanPath = safeRepoPath(String(req.query.path ?? ''))
    if (!ch || !cleanPath) {
      sendApiError(req, res, 'PATH_INVALID')
      return
    }
    const file = ch.files.get(cleanPath)
    if (!file) {
      sendApiError(req, res, 'FILE_NOT_FOUND')
      return
    }
    res.json({ path: file.path, lang: file.lang, content: file.content, line_count: file.lineCount, sha256: file.sha256 })
  })

  router.get('/challenges/:challengeId/search', requireAuth, requireRulesAccepted, (req, res) => {
    const ch = store.challenges.get(String(req.params.challengeId))
    const q = String(req.query.q ?? '').trim().toLowerCase()
    if (!ch || q.length < 2) {
      sendApiError(req, res, 'VALIDATION_ERROR', { q: 'Query must be at least 2 characters.' })
      return
    }
    const results: Array<{ path: string; line_number: number; text: string }> = []
    for (const f of ch.files.values()) {
      const lines = f.content.split('\n')
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].toLowerCase().includes(q)) {
          results.push({ path: f.path, line_number: i + 1, text: lines[i].slice(0, 200) })
          if (results.length >= 50) break
        }
      }
      if (results.length >= 50) break
    }
    res.json({ results })
  })

  router.get('/submissions', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const rows = Array.from(store.submissions.values())
      .filter((s) => s.teamId === ctx.team.id)
      .sort((a, b) => b.receivedAt.localeCompare(a.receivedAt))
      .map((s) => {
        const st = store.stages.get(s.stageId)
        const released = Boolean(st?.resultsPublishedAt) && ['released', 'final'].includes(st?.status ?? '')
        return {
          id: s.id,
          kind: s.kind,
          title: s.title,
          file_path: s.filePath,
          line_start: s.lineStart,
          line_end: s.lineEnd,
          category: s.category,
          receipt_code: s.receiptCode,
          received_at: s.receivedAt,
          flag_code: s.flagCode,
          status: released ? s.status : 'received',
          matched_bug_code: released ? s.matchedBugCode : null,
          points_visible: released ? s.points : null,
        }
      })
    res.json({ submissions: rows })
  })

  router.post('/submissions', requireAuth, requireRulesAccepted, (req, res) => {
    const r = req as RequestWithAuth
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const { p, ev, team } = ctx
    const subFlag = store.featureFlags.get('flag_submissions_enabled')
    if (subFlag && !subFlag.effectiveEnabled) {
      sendApiError(req, res, 'SUBMISSIONS_DISABLED')
      return
    }
    const kind = String(req.body?.kind ?? 'bug_report')
    const challengeId = team.repoChoice?.challengeVersionId ?? null
    const stage = store.stagesForEvent(ev.id).find((s) => s.status === 'active') ?? store.stagesForEvent(ev.id)[0]
    if (!stage) {
      sendApiError(req, res, 'ROUND_NOT_ACTIVE')
      return
    }

    if (kind === 'ctf_flag') {
      const submittedFlag = String(req.body?.flag_code ?? '').trim()
      const flags = challengeId ? (store.gtFlags.get(challengeId) ?? []) : Array.from(store.gtFlags.values()).flat()
      const hit = flags.find((f) => f.plaintext === submittedFlag)
      if (!hit) {
        sendApiError(req, res, 'FLAG_INVALID')
        return
      }
      const already = Array.from(store.submissions.values()).some(
        (s) => s.teamId === team.id && s.kind === 'ctf_flag' && s.matchedBugCode === hit.flagKey,
      )
      if (already) {
        sendApiError(req, res, 'FLAG_ALREADY_SUBMITTED')
        return
      }
      const subId = crypto.randomUUID()
      const nowIso = new Date().toISOString()
      const receiptCode = `FLAG-${crypto.randomBytes(3).toString('hex').toUpperCase()}`
      store.submissions.set(subId, {
        id: subId,
        eventId: ev.id,
        stageId: stage.id,
        challengeVersionId: challengeId,
        teamId: team.id,
        authorId: p.id,
        levelNo: null,
        kind: 'ctf_flag',
        title: `CTF Flag ${hit.flagKey}`,
        filePath: null,
        lineStart: null,
        lineEnd: null,
        category: null,
        flagCode: '[REDACTED]',
        receiptCode,
        receivedAt: nowIso,
        status: 'matched',
        matchedBugCode: hit.flagKey,
        points: hit.points,
        payload: { flag_key: hit.flagKey },
        idempotencyKey: null,
      })
      store.ledgerEntries.push({
        id: crypto.randomUUID(),
        eventId: ev.id,
        stageId: stage.id,
        teamId: team.id,
        submissionId: subId,
        component: 'ctf_bonus',
        kind: 'bonus',
        points: hit.points,
        reasonCode: `FLAG_${hit.flagKey}`,
        createdAt: nowIso,
      })
      appendAudit({
        actorId: p.id,
        actorRole: p.role,
        action: 'flag.submitted',
        entityType: 'submission',
        entityId: subId,
        requestId: r.requestId,
        details: { flag_key: hit.flagKey, points: hit.points },
      })
      res.status(202).json({
        submission_id: subId,
        receipt_code: receiptCode,
        received_at: nowIso,
        status: 'received',
        replay: false,
        team_id: team.id,
      })
      return
    }

    const subId = crypto.randomUUID()
    const nowIso = new Date().toISOString()
    const receiptCode = `FB-${crypto.randomBytes(3).toString('hex').toUpperCase()}`
    store.submissions.set(subId, {
      id: subId,
      eventId: ev.id,
      stageId: stage.id,
      challengeVersionId: challengeId,
      teamId: team.id,
      authorId: p.id,
      levelNo: null,
      kind: 'bug_report',
      title: String(req.body?.title ?? 'Bug report'),
      filePath: req.body?.file_path ?? null,
      lineStart: req.body?.line_start ?? null,
      lineEnd: req.body?.line_end ?? null,
      category: req.body?.category ?? 'logic',
      flagCode: null,
      receiptCode,
      receivedAt: nowIso,
      status: 'queued_review',
      matchedBugCode: null,
      points: 0,
      payload: req.body ?? {},
      idempotencyKey: null,
    })
    res.status(202).json({
      submission_id: subId,
      receipt_code: receiptCode,
      received_at: nowIso,
      status: 'received',
      replay: false,
      team_id: team.id,
    })
  })

  router.get('/submissions/:submissionId', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const sub = store.submissions.get(String(req.params.submissionId))
    if (!sub || sub.teamId !== ctx.team.id) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const st = store.stages.get(sub.stageId)
    const released = Boolean(st?.resultsPublishedAt) && ['released', 'final'].includes(st?.status ?? '')
    res.json({
      id: sub.id,
      kind: sub.kind,
      title: sub.title,
      file_path: sub.filePath,
      line_start: sub.lineStart,
      line_end: sub.lineEnd,
      category: sub.category,
      receipt_code: sub.receiptCode,
      received_at: sub.receivedAt,
      flag_code: sub.flagCode,
      status: released ? sub.status : 'received',
      payload: sub.payload,
      released,
      matched_bug_code: released ? sub.matchedBugCode : null,
      points: released ? sub.points : null,
    })
  })

  router.post('/submissions/:submissionId/dispute', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const dispFlag = store.featureFlags.get('flag_disputes_enabled')
    if (dispFlag && !dispFlag.effectiveEnabled) {
      sendApiError(req, res, 'DISPUTES_DISABLED')
      return
    }
    const sub = store.submissions.get(String(req.params.submissionId))
    if (!sub || sub.teamId !== ctx.team.id) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const statement = String(req.body?.statement ?? '').trim()
    if (statement.length < 10) {
      sendApiError(req, res, 'VALIDATION_ERROR', { statement: 'Dispute statement must be at least 10 characters.' })
      return
    }
    const did = crypto.randomUUID()
    store.disputes.set(did, {
      id: did,
      eventId: sub.eventId,
      submissionId: sub.id,
      teamId: ctx.team.id,
      status: 'open',
      statement,
      resolution: null,
      createdAt: new Date().toISOString(),
      title: sub.title,
      receiptCode: sub.receiptCode,
    })
    appendAudit({
      actorId: ctx.p.id,
      actorRole: ctx.p.role,
      action: 'dispute.created',
      entityType: 'dispute',
      entityId: did,
      requestId: r.requestId,
      details: { submission_id: sub.id },
    })
    res.status(201).json({ ok: true, id: did })
  })

  router.get('/drafts/:challengeId', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const key = `${r.principal!.id}:${req.params.challengeId}`
    const d = store.challengeDrafts.get(key)
    res.json(d ? { payload: d.payload, version: d.version, updated_at: d.updatedAt } : { payload: {}, version: 0, updated_at: null })
  })

  router.put('/drafts/:challengeId', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const key = `${r.principal!.id}:${req.params.challengeId}`
    const prev = store.challengeDrafts.get(key)
    const ver = prev ? prev.version + 1 : 1
    store.challengeDrafts.set(key, {
      payload: (req.body?.payload as Record<string, any>) ?? {},
      version: ver,
      updatedAt: new Date().toISOString(),
    })
    res.json({ version: ver })
  })

  router.get('/leaderboard/:stageId', requireAuth, (req, res) => {
    const r = req as RequestWithAuth
    const stageId = String(req.params.stageId)
    const stage = store.stages.get(stageId)
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const isParticipant = r.principal!.role === 'participant'
    if (isParticipant && (!stage.resultsPublishedAt || !['released', 'final'].includes(stage.status))) {
      res.json({ visible: false, message: 'Results have not been released yet.' })
      return
    }
    const snap = store.leaderboardSnapshots.get(stageId)
    if (!snap) {
      res.json({ visible: true, snapshot: null, message: 'No results published yet.' })
      return
    }
    res.json({
      visible: true,
      version: snap.version,
      snapshot: {
        stage_id: stageId,
        event_id: stage.eventId,
        rows: snap.rows,
        generated_at: snap.generatedAt,
      },
      generated_at: snap.generatedAt,
    })
  })

  router.get('/results/:stageId', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const stage = store.stages.get(String(req.params.stageId))
    if (!stage) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (!stage.resultsPublishedAt || !['released', 'final'].includes(stage.status)) {
      sendApiError(req, res, 'RELEASE_BLOCKED', { reason: 'Feedback not released for this stage.' })
      return
    }
    const entries = store.ledgerEntries.filter((l) => l.stageId === stage.id && l.teamId === ctx.team.id)
    const byComponent: Record<string, number> = {}
    let total = 0
    let penalties = 0
    for (const l of entries) {
      total += l.points
      if (l.kind === 'penalty') penalties += l.points
      else byComponent[l.component] = (byComponent[l.component] ?? 0) + l.points
    }
    const allTeams = Array.from(store.teams.values()).filter((t) => t.eventId === stage.eventId)
    const higherCount = allTeams.filter((t) => {
      const tPts = store.ledgerEntries
        .filter((l) => l.stageId === stage.id && l.teamId === t.id)
        .reduce((acc, x) => acc + x.points, 0)
      return tPts > total
    }).length

    res.json({
      released: true,
      total: Number(total.toFixed(2)),
      by_component: byComponent,
      penalties: Number(penalties.toFixed(2)),
      rank: higherCount + 1,
      entries: entries.map((e) => {
        const sub = e.submissionId ? store.submissions.get(e.submissionId) : undefined
        return {
          component: e.component,
          kind: e.kind,
          points: e.points,
          reason_code: e.reasonCode,
          title: sub?.title ?? null,
          receipt_code: sub?.receiptCode ?? null,
          matched_bug_code: sub?.matchedBugCode ?? null,
          received_at: sub?.receivedAt ?? e.createdAt,
        }
      }),
    })
  })

  /* ---------------- v3.6 Workspace Sync & Execution Control Plane ---------------- */

  router.get('/workspaces', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const items = Array.from(store.workspaces.values())
      .filter((w) => w.teamId === ctx.team.id)
      .sort((a, b) => a.levelNo - b.levelNo)
      .map((w) => ({
        workspace_id: w.workspaceId,
        level_no: w.levelNo,
        status: w.status,
        revision: w.revision,
        snapshot_revision: w.snapshotRevision,
        write_epoch: w.writeEpoch,
        auth_version: w.authVersion,
        deadline: w.deadline,
        base_commit: w.baseCommit,
      }))
    res.json({ workspaces: items })
  })

  router.post('/workspaces/lease', requireAuth, requireRulesAccepted, (req, res) => {
    const levelNo = Number(req.body?.level_no)
    if (levelNo < 3 || levelNo > 4) {
      sendApiError(req, res, 'VALIDATION_ERROR', { level_no: 'Workspace lease is only valid for Levels 3 and 4.' })
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const ws = getOrCreateTeamWorkspace(ctx.team.id, ctx.ev.id, levelNo)
    const exp = new Date(Date.now() + 300_000).toISOString()
    const token = Buffer.from(JSON.stringify({ wid: ws.workspaceId, uid: ctx.p.id, epoch: ws.writeEpoch, exp })).toString('base64url')
    res.json({
      lease_token: token,
      lease_expires_at: exp,
      write_epoch: ws.writeEpoch,
      auth_version: ws.authVersion,
      write_until: ws.deadline,
      status: ws.status,
      level_no: ws.levelNo,
      revision: ws.revision,
      state_hash: ws.stateHash,
      snapshot_revision: ws.snapshotRevision,
      workspace_id: ws.workspaceId,
    })
  })

  router.post('/workspaces/:workspaceId/lease/renew', requireAuth, (req, res) => {
    const ws = store.workspaces.get(String(req.params.workspaceId))
    if (!ws) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const exp = new Date(Date.now() + 300_000).toISOString()
    const token = Buffer.from(JSON.stringify({ wid: ws.workspaceId, epoch: ws.writeEpoch, exp })).toString('base64url')
    res.json({
      lease_token: token,
      lease_expires_at: exp,
      write_epoch: ws.writeEpoch,
      auth_version: ws.authVersion,
      write_until: ws.deadline,
      status: ws.status,
      level_no: ws.levelNo,
      revision: ws.revision,
      state_hash: ws.stateHash,
      snapshot_revision: ws.snapshotRevision,
      workspace_id: ws.workspaceId,
    })
  })

  router.patch('/workspaces/:workspaceId/changes', requireAuth, requireRulesAccepted, (req, res) => {
    const ws = store.workspaces.get(String(req.params.workspaceId))
    if (!ws) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    if (ws.status === 'frozen') {
      sendApiError(req, res, 'WORKSPACE_NOT_OPEN')
      return
    }
    const leaseHeader = String(req.headers['x-workspace-lease'] || '').trim()
    if (!leaseHeader) {
      sendApiError(req, res, 'WORKSPACE_LEASE_EXPIRED')
      return
    }
    const { client_change_id, base_revision, change_bytes, change_hash } = req.body ?? {}
    if (!client_change_id || typeof change_bytes !== 'string' || typeof change_hash !== 'string') {
      sendApiError(req, res, 'VALIDATION_ERROR')
      return
    }
    const existingReceipt = ws.receipts.get(client_change_id)
    if (existingReceipt) {
      if (existingReceipt.change_hash !== change_hash) {
        sendApiError(req, res, 'IDEMPOTENCY_CONFLICT')
        return
      }
      res.json({ ...existingReceipt, replay: true })
      return
    }
    const computedHash = crypto.createHash('sha256').update(change_bytes).digest('hex')
    if (computedHash !== change_hash) {
      sendApiError(req, res, 'VALIDATION_ERROR', { change_hash: 'SHA-256 mismatch over change_bytes.' })
      return
    }
    if (Number(base_revision) !== ws.revision) {
      sendApiError(req, res, 'REVISION_CONFLICT', {
        current_revision: ws.revision,
        state_hash: ws.stateHash,
        document: ws.files,
      })
      return
    }
    let parsedFiles: Record<string, { content: string; mode: string }>
    try {
      const parsed = JSON.parse(change_bytes) as { files?: Record<string, { content: string; mode: string }> }
      parsedFiles = parsed.files ?? {}
    } catch {
      sendApiError(req, res, 'VALIDATION_ERROR', { change_bytes: 'Invalid JSON payload.' })
      return
    }
    ws.files = parsedFiles
    ws.revision += 1
    ws.stateHash = computedHash
    const committedAt = new Date().toISOString()
    ws.revisions.push({ revision: ws.revision, stateHash: ws.stateHash, committedAt, clientChangeId: client_change_id })
    const receipt = {
      client_change_id,
      workspace_id: ws.workspaceId,
      revision: ws.revision,
      change_hash: ws.stateHash,
      committed_at: committedAt,
      replay: false,
    }
    ws.receipts.set(client_change_id, receipt)
    wsNotifyFn?.(ws.workspaceId, { workspace_id: ws.workspaceId, revision: ws.revision, state_hash: ws.stateHash })
    res.json(receipt)
  })

  router.get('/workspaces/:workspaceId/document', requireAuth, (req, res) => {
    const ws = store.workspaces.get(String(req.params.workspaceId))
    if (!ws) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    res.json({
      workspace_id: ws.workspaceId,
      revision: ws.revision,
      state_hash: ws.stateHash,
      files: ws.files,
      frozen: ws.status === 'frozen',
      lease: {
        write_epoch: ws.writeEpoch,
        auth_version: ws.authVersion,
        expires_at: new Date(Date.now() + 300_000).toISOString(),
      },
    })
  })

  router.get('/workspaces/:workspaceId/revisions/current', requireAuth, (req, res) => {
    const ws = store.workspaces.get(String(req.params.workspaceId))
    if (!ws) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    res.json({
      workspace_id: ws.workspaceId,
      revision: ws.revision,
      state_hash: ws.stateHash,
      snapshot_revision: ws.snapshotRevision,
    })
  })

  router.post('/execution/sessions', requireAuth, (req, res) => {
    const execFlag = store.featureFlags.get('flag_execution_enabled')
    if (execFlag && !execFlag.effectiveEnabled) {
      sendApiError(req, res, 'EXECUTION_DISABLED')
      return
    }
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const sid = crypto.randomUUID()
    store.executionSessions.set(sid, {
      sessionId: sid,
      teamId: ctx.team.id,
      workspaceId: String(req.body?.workspace_id ?? ''),
      levelNo: Number(req.body?.level_no ?? 3),
      state: 'active',
      leaseToken: null,
    })
    res.json({ session_id: sid, admitted: true, level_no: Number(req.body?.level_no ?? 3) })
  })

  router.post('/execution/sessions/lease', requireAuth, (req, res) => {
    const sessionId = String(req.body?.session_id ?? '')
    const es = store.executionSessions.get(sessionId)
    if (!es) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    const token = crypto.randomBytes(24).toString('base64url')
    es.leaseToken = token
    res.json({ lease_token: token, ttl_s: 300 })
  })

  router.get('/execution/challenges/:cvId/commands', requireAuth, (req, res) => {
    const cmds = store.challengeCommands.get(String(req.params.cvId)) ?? []
    res.json({ commands: cmds.filter((c) => c.enabled) })
  })

  router.post('/execution/practice', requireAuth, (req, res) => {
    const execFlag = store.featureFlags.get('flag_execution_enabled')
    if (execFlag && !execFlag.effectiveEnabled) {
      sendApiError(req, res, 'EXECUTION_DISABLED')
      return
    }
    const jobId = crypto.randomUUID()
    const commandKey = String(req.body?.command_key ?? 'test')
    store.practiceJobs.set(jobId, {
      jobId,
      sessionId: String(req.body?.session_id ?? ''),
      commandKey,
      status: 'completed',
      exitCode: 0,
      output: `[runner] Executed ${commandKey} (in-memory sandbox simulation completed).\n`,
      createdAt: Date.now(),
    })
    res.status(202).json({ job_id: jobId, status: 'queued', command_key: commandKey })
  })

  router.get('/execution/practice/:jobId', requireAuth, (req, res) => {
    const job = store.practiceJobs.get(String(req.params.jobId))
    if (!job) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    res.json({
      job_id: job.jobId,
      status: job.status,
      exit_code: job.exitCode,
      output: job.output,
      output_truncated: false,
    })
  })

  router.post('/execution/practice/:jobId/cancel', requireAuth, (req, res) => {
    const job = store.practiceJobs.get(String(req.params.jobId))
    if (!job) {
      sendApiError(req, res, 'NOT_FOUND')
      return
    }
    job.status = 'cancelled'
    res.json({ job_id: job.jobId, cancelled: true })
  })

  router.post('/malpractice/events', requireAuth, (req, res) => {
    const ctx = getMemberContext(req, res)
    if (!ctx) return
    const type = String(req.body?.type ?? 'tab_blur')
    const id = crypto.randomUUID()
    const nowIso = new Date().toISOString()
    store.incidents.set(id, {
      id,
      eventId: ctx.ev.id,
      teamId: ctx.team.id,
      teamName: ctx.team.name,
      participantId: ctx.p.id,
      participantName: ctx.p.name,
      type,
      timestamp: nowIso,
      roundId: null,
      roundName: null,
      severity: 'low',
      status: 'new',
      warningIssued: false,
      penaltyApplied: false,
      details: req.body?.details ?? {},
      events: [{ id: crypto.randomUUID(), timestamp: nowIso, kind: 'reported', detail: `Telemetry event: ${type}`, actorId: ctx.p.id }],
      notes: [],
    })
    res.status(201).json({ ok: true, id })
  })

  return router
}
