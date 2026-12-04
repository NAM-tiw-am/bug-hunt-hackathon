import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import type {
  AnnouncementRecord,
  ArtifactRecord,
  AuditEntryRecord,
  ChallengeFileEntry,
  ChallengeVersionRecord,
  ConfigRevisionRecord,
  DisputeRecord,
  EventRecord,
  FeatureFlagRecord,
  GtBugRecord,
  GtFlagRecord,
  IncidentRecord,
  LedgerEntryRecord,
  ParticipantProgressRecord,
  ReadinessItemRecord,
  RepoOptionRecord,
  ReviewItemRecord,
  Role,
  SessionRecord,
  StageRecord,
  SubmissionRecord,
  TeamRecord,
  UserRecord,
  WorkspaceRecord,
} from './types.js'

const REPO_ROOT = path.resolve(process.cwd())
const ORGANIZER_DIR = path.join(REPO_ROOT, 'organizer')
const DEV_PASSWORD = 'Dev-only!Passw0rd!'

const SIGNING_FALLBACK = process.env.JWT_SECRET || 'dev-bughunt-audit-key'

function makeScryptHash(password: string, salt: string): string {
  return crypto.scryptSync(password, salt, 32).toString('hex')
}

function langFromPath(rel: string): string {
  const ext = rel.split('.').pop()?.toLowerCase() ?? ''
  const map: Record<string, string> = {
    js: 'javascript',
    ts: 'typescript',
    html: 'html',
    css: 'css',
    json: 'json',
    md: 'markdown',
    py: 'python',
    sql: 'sql',
    conf: 'text',
    txt: 'text',
  }
  return map[ext] ?? 'text'
}

export function safeParticipantFiles(baseDir: string): string[] {
  const manifestPath = path.join(baseDir, 'PARTICIPANT_FILES.json')
  if (!fs.existsSync(manifestPath)) return []
  const raw = JSON.parse(fs.readFileSync(manifestPath, 'utf8')) as { files?: string[] }
  const files = raw.files ?? []
  const resolvedBase = path.resolve(baseDir)
  return files.filter((rel) => {
    if (!rel || rel.startsWith('/') || rel.includes('\\') || rel.split('/').includes('..')) return false
    const resolved = path.resolve(resolvedBase, rel)
    if (!resolved.startsWith(resolvedBase + path.sep)) return false
    const baseName = path.basename(rel).toLowerCase()
    if (baseName === 'answer-key.md' || baseName === 'organizer_answer_key.md') return false
    return fs.existsSync(resolved) && fs.statSync(resolved).isFile()
  })
}

export const RULES_MD = `# Fall Back - Competition Rules

## 1. Participation
- Teams of 4-5 participants, registered by the Software Development Club, VIT Bhopal University.
- Accounts are personal; sharing an account between people is prohibited.
- The event is offline, at the venue, on 6 December 2026, for 180 minutes.

## 2. Main task
- Every team receives the same preconfigured full-stack application with
  intentionally planted defects. The competition runs as four levels, in order:
  Level 1: Find the Bugs, Level 2: Trace the Cross-File Defect, Level 3: Repair
  and Side Quest, Level 4: Tests and Documentation. There is no backtracking.
- The team lead locks one of the two repository options (A or B) before Level 1.
- A level opens for a participant only when every teammate has submitted (or been
  auto-submitted) the previous level.
- Level 1 and Level 2 reports need a target file, a line range (max 25 lines), a
  category, a title, and an explanation; Level 2 locations are ordered. Evidence
  is required for borderline matches.
- Level 3 and Level 4 accept a fix artifact (.zip, .diff, .patch); the platform
  stores and inspects it and never executes participant code.

## 3. Scoring (provisional, frozen before the event)
- Main score: functional tests 50%, code review 30%, evidence/report quality 20%.
- Verified CTF flags award bonus points, capped at 100 points total per team.
- Claimed severity is informational; points come from the ground truth.
- Definitively invalid reports may carry a small capped penalty, applied only
  at finalization. Plausible but unmatched reports go to human review.
- Tie-breakers: total score, then fewer invalid reports, then earlier last
  accepted finding.

## 4. Conduct and scope
- Attack ONLY the provided challenge application on your own machine.
- Attacking the platform, the venue network, other teams, or any external
  system is prohibited and grounds for disqualification.
- Do not share findings, code, or flags between teams. Screenshots of the
  challenge and external AI tools are prohibited for the main task.
- Feedback on reports is hidden until results are released; probing the
  evaluation with template reports is a violation.

## 5. Appeals
- After results are released, teams may dispute any result through the
  platform within the announced window. Resolutions are final.

## 6. Platform security safe harbor
- Found a vulnerability in the platform itself? Report it privately to the
  organizers immediately. Good-faith reports are welcomed and will not be
  penalized.
`

const LEVEL_NAMES: Record<number, string> = {
  1: 'Level 1: Find the Bugs',
  2: 'Level 2: Trace the Cross-File Defect',
  3: 'Level 3: Repair and Side Quest',
  4: 'Level 4: Tests and Documentation',
}

const LEVEL_EXPLAIN_MD: Record<number, string> = {
  1: 'The app ships with twelve failing checks and twelve matching hints. Run the checks (npm run tc:l1), reproduce each failure, find the single line responsible, and file one report per failure. A report needs a file, a line range, a category, and an explanation of why the line causes the failure.',
  2: 'Ten defects each span two or three files. Error messages and logs are your trail. File one report per defect with the locations in the order you followed them. Naming only the visible failure is not enough.',
  3: 'Fix the ten repair tickets in your editable workspace. The workspace brief (repair set, agent rules, prompt template, handoff draft) is delivered when your team enters the Level 3 workspace. Verify every change against the documented behaviour before you submit. The side quest pack is optional, is not part of this repository, and awards capped bonus points through the flag-code endpoint.',
  4: 'Your Level 3 repairs are frozen. Add a regression test for each repaired ticket under test/regression/ and update the documentation so the repository tells the truth. A test that does not fail on the original defect does not count.',
}

const REPAIR_SET_TICKETS = [
  'P1-01',
  'P1-04',
  'P1-06',
  'P1-08',
  'P1-12',
  'P2-01',
  'P2-02',
  'P2-04',
  'P2-07',
  'P2-09',
]

export class PlatformStore {
  tenantId = crypto.randomUUID()
  tenantSlug = 'sdc-vitb'
  tenantName = 'Software Development Club, VIT Bhopal University'

  users = new Map<string, UserRecord>()
  sessions = new Map<string, SessionRecord>()
  events = new Map<string, EventRecord>()
  configRevisions = new Map<string, ConfigRevisionRecord[]>()
  stages = new Map<string, StageRecord>()
  challenges = new Map<string, ChallengeVersionRecord>()
  repoOptions = new Map<string, RepoOptionRecord[]>()
  teams = new Map<string, TeamRecord>()
  acceptances = new Set<string>()
  progress = new Map<string, ParticipantProgressRecord>()
  levelDrafts = new Map<string, { payload: Record<string, any>; version: number; updatedAt: string }>()
  challengeDrafts = new Map<string, { payload: Record<string, any>; version: number; updatedAt: string }>()
  submissions = new Map<string, SubmissionRecord>()
  idempotencySubmissions = new Map<string, SubmissionRecord>()
  idempotencyRepoLock = new Map<string, string>()
  reviewItems = new Map<string, ReviewItemRecord>()
  ledgerEntries: LedgerEntryRecord[] = []
  announcements: AnnouncementRecord[] = []
  readinessItems = new Map<string, ReadinessItemRecord[]>()
  auditEntries: AuditEntryRecord[] = []
  disputes = new Map<string, DisputeRecord>()
  incidents = new Map<string, IncidentRecord>()
  artifacts = new Map<string, ArtifactRecord>()
  workspaces = new Map<string, WorkspaceRecord>()
  timeAdjustments: Array<{ id: string; stageId: string; userId: string | null; deltaSeconds: number; reasonCode: string }> = []
  leaderboardSnapshots = new Map<string, { version: number; generatedAt: string; visibility: 'hidden' | 'public'; rows: any[] }>()
  executionSessions = new Map<string, { sessionId: string; teamId: string; workspaceId: string; levelNo: number; state: string; leaseToken: string | null }>()
  practiceJobs = new Map<string, { jobId: string; sessionId: string; commandKey: string; status: 'queued' | 'running' | 'completed' | 'cancelled' | 'failed'; exitCode: number | null; output: string; createdAt: number }>()
  featureFlags = new Map<string, FeatureFlagRecord>()
  toolchains = new Map<string, any>()
  challengeCommands = new Map<string, any[]>()

  // Restricted organizer-only ground truth stored separately in memory
  gtBugs = new Map<string, GtBugRecord[]>()
  gtFlags = new Map<string, GtFlagRecord[]>()

  constructor() {
    this.seed()
  }

  activeEvent(): EventRecord | undefined {
    const all = Array.from(this.events.values()).sort((a, b) => b.createdAt.localeCompare(a.createdAt))
    return all.find((e) => ['live', 'ready', 'closed', 'finalized'].includes(e.status)) ?? all[0]
  }

  teamForUser(userId: string, eventId?: string): TeamRecord | undefined {
    for (const t of this.teams.values()) {
      if (eventId && t.eventId !== eventId) continue
      if (t.members.some((m) => m.userId === userId)) return t
    }
    return undefined
  }

  initParticipantFlow(eventId: string, userId: string): ParticipantProgressRecord {
    const existing = this.progress.get(userId)
    if (existing) return existing
    const team = this.teamForUser(userId, eventId)
    const l1Status = team?.repoChoice ? 'available' : 'locked'
    const rec: ParticipantProgressRecord = {
      userId,
      eventId,
      pointerLevel: 1,
      pointerNode: 'explain',
      levels: {
        1: { status: l1Status, submissionId: null, submittedAt: null },
        2: { status: 'locked', submissionId: null, submittedAt: null },
        3: { status: 'locked', submissionId: null, submittedAt: null },
        4: { status: 'locked', submissionId: null, submittedAt: null },
      },
    }
    this.progress.set(userId, rec)
    return rec
  }

  stagesForEvent(eventId: string): StageRecord[] {
    return Array.from(this.stages.values())
      .filter((s) => s.eventId === eventId)
      .sort((a, b) => a.ordinal - b.ordinal)
  }

  levelStage(eventId: string, levelNo: number): StageRecord | undefined {
    return Array.from(this.stages.values()).find(
      (s) => s.eventId === eventId && s.kind === 'level' && s.ordinal === levelNo,
    )
  }

  effectiveEnd(stage: StageRecord, userId: string | null): string | null {
    if (!stage.endsAt) return null
    const base = new Date(stage.endsAt).getTime()
    const delta = this.timeAdjustments
      .filter((a) => a.stageId === stage.id && (a.userId === null || a.userId === userId))
      .reduce((acc, a) => acc + a.deltaSeconds, 0)
    return new Date(base + delta * 1000).toISOString()
  }

  computeGate(eventId: string, userId: string, teamId: string | undefined, levelNo: number) {
    const stage = this.levelStage(eventId, levelNo)
    if (!stage) {
      return { allowed: false, reason: 'Level not configured yet.', waiting_on: [], stage_status: null }
    }
    if (stage.status === 'paused') {
      return {
        allowed: false,
        reason: 'This level is paused by an organizer.',
        waiting_on: [],
        stage_status: stage.status,
      }
    }
    const now = Date.now()
    if (stage.status !== 'active' || !stage.startsAt || now < new Date(stage.startsAt).getTime()) {
      return {
        allowed: false,
        reason: stage.status === 'armed' ? 'Level window has not started yet.' : 'This level is not active yet.',
        waiting_on: [],
        stage_status: stage.status,
      }
    }
    const effEnd = this.effectiveEnd(stage, userId)
    if (effEnd && now > new Date(effEnd).getTime() + stage.graceSeconds * 1000) {
      return {
        allowed: false,
        reason: 'The window for this level has closed.',
        waiting_on: [],
        stage_status: stage.status,
      }
    }
    const team = teamId ? this.teams.get(teamId) : undefined
    if (!team || !team.repoChoice) {
      return {
        allowed: false,
        reason: 'Your team lead must select and lock a repository option first.',
        waiting_on: [],
        stage_status: stage.status,
      }
    }
    const ptr = this.initParticipantFlow(eventId, userId)
    const curStatus = ptr.levels[levelNo]?.status
    if (curStatus === 'submitted' || curStatus === 'auto_submitted') {
      return {
        allowed: false,
        reason: 'You have already submitted this level.',
        waiting_on: [],
        stage_status: stage.status,
      }
    }
    if (levelNo > 1) {
      const prevNo = levelNo - 1
      const waitingOn: Array<{ name: string; status: string }> = []
      for (const m of team.members) {
        const u = this.users.get(m.userId)
        const mp = this.initParticipantFlow(eventId, m.userId)
        const st = mp.levels[prevNo]?.status ?? 'locked'
        if (st !== 'submitted' && st !== 'auto_submitted') {
          waitingOn.push({ name: u?.name ?? 'Teammate', status: st })
        }
      }
      if (waitingOn.length > 0) {
        return {
          allowed: false,
          reason: `Waiting for ${waitingOn.length} teammate(s) to finish Level ${prevNo}.`,
          waiting_on: waitingOn,
          stage_status: stage.status,
        }
      }
    }
    return {
      allowed: true,
      reason: 'Ready to enter level.',
      waiting_on: [],
      stage_status: stage.status,
    }
  }

  private addAudit(actorId: string | null, actorRole: string, action: string, entityType: string, entityId: string | null, details: Record<string, any> | null = null) {
    const seq = this.auditEntries.length + 1
    const prevHash = this.auditEntries.length > 0 ? this.auditEntries[this.auditEntries.length - 1].entryHash : 'GENESIS'
    const ts = new Date().toISOString()
    const payload = JSON.stringify({ seq, ts, actorId, actorRole, action, entityType, entityId, requestId: 'seed', details, prevHash })
    const entryHash = crypto.createHmac('sha256', SIGNING_FALLBACK).update(payload).digest('hex')
    this.auditEntries.push({
      seq,
      ts,
      actorId,
      actorRole,
      action,
      entityType,
      entityId,
      requestId: 'seed',
      details,
      prevHash,
      entryHash,
    })
  }

  private ingestChallenge(baseDir: string, eventId: string, slug: string, title: string): ChallengeVersionRecord {
    const filePaths = safeParticipantFiles(baseDir)
    const files = new Map<string, ChallengeFileEntry>()
    for (const rel of filePaths) {
      const fullPath = path.join(baseDir, rel)
      const content = fs.readFileSync(fullPath, 'utf8')
      const sha256 = crypto.createHash('sha256').update(content).digest('hex')
      const sizeBytes = Buffer.byteLength(content, 'utf8')
      const lineCount = content.split('\n').length
      files.set(rel, { path: rel, lang: langFromPath(rel), content, sha256, sizeBytes, lineCount })
    }
    const readmePath = path.join(baseDir, 'README.md')
    const instructionsMd = fs.existsSync(readmePath) ? fs.readFileSync(readmePath, 'utf8') : `# ${title}`
    const contentHash = 'sha256:' + crypto.createHash('sha256').update(JSON.stringify(filePaths)).digest('hex')
    const nowIso = new Date().toISOString()
    const cv: ChallengeVersionRecord = {
      id: crypto.randomUUID(),
      eventId,
      slug,
      title,
      version: 1,
      status: 'published',
      instructionsMd,
      contentHash,
      frozenAt: nowIso,
      publishedAt: nowIso,
      createdAt: nowIso,
      files,
    }
    this.challenges.set(cv.id, cv)
    return cv
  }

  private loadManifestBugs(manifestFile: string, challengeVersionId: string): GtBugRecord[] {
    const p = path.join(ORGANIZER_DIR, manifestFile)
    if (!fs.existsSync(p)) return []
    const parsed = JSON.parse(fs.readFileSync(p, 'utf8')) as { bugs?: any[] }
    return (parsed.bugs ?? []).map((b) => ({
      id: crypto.randomUUID(),
      challengeVersionId,
      code: b.code,
      ticket: b.ticket ?? null,
      level: b.level !== undefined && b.level !== null ? Number(b.level) : null,
      title: b.title,
      severity: b.severity ?? 'medium',
      category: b.category ?? 'logic',
      points: Number(b.points ?? 20),
      rootCauseGroup: b.root_cause_group ?? b.code,
      explanation: b.explanation ?? '',
      fixGuidance: b.fix_guidance ?? null,
      aliases: b.aliases ?? [],
      locations: (b.locations ?? []).map((l: any) => ({
        filePath: l.file_path,
        lineStart: Number(l.line_start ?? 1),
        lineEnd: Number(l.line_end ?? 1),
        primary: Boolean(l.primary),
      })),
    }))
  }

  private seed() {
    const now = Date.now()
    const isoOffset = (min: number) => new Date(now + min * 60_000).toISOString()
    const sharedSalt = crypto.randomBytes(16).toString('hex')
    const sharedHash = makeScryptHash(DEV_PASSWORD, sharedSalt)

    const createUser = (email: string, name: string, role: Role): UserRecord => {
      const u: UserRecord = {
        id: crypto.randomUUID(),
        tenantId: this.tenantId,
        email,
        name,
        role,
        passwordSalt: sharedSalt,
        passwordHash: sharedHash,
        passwordSet: true,
        tokenVersion: 1,
        createdAt: new Date(now).toISOString(),
      }
      this.users.set(u.id, u)
      return u
    }

    createUser('admin@example.com', 'Platform Admin', 'admin')
    const organizer = createUser('organizer@example.com', 'Kalpesh Parashar', 'organizer')
    createUser('organizer2@example.com', 'Aashish Prasad', 'organizer')
    createUser('reviewer1@example.com', 'Reviewer One', 'reviewer')
    createUser('reviewer2@example.com', 'Reviewer Two', 'reviewer')

    const eventId = crypto.randomUUID()
    const eventConfig = {
      features: { runner_enabled: false, ai_assessment_enabled: false, telemetry_enabled: false },
      scoring: {
        weights: { functional_test: 0.5, code_review: 0.3, evidence_report: 0.2 },
        ctf_bonus_cap_points: 100,
        default_review_quality: 0.8,
      },
      schedule: [
        { phase: 'Registration and Technical Setup', duration_minutes: 15 },
        { phase: 'Event Briefing and Instructions', duration_minutes: 10 },
        { phase: 'Part 1: Setup and Bug Reconnaissance', duration_minutes: 30 },
        { phase: 'Part 2: Debugging and Root-Cause Analysis', duration_minutes: 35 },
        { phase: 'Part 3: Full-Stack Repair and CTF Side Quests', duration_minutes: 60 },
        { phase: 'Part 4: Testing, Verification and Demonstration', duration_minutes: 25 },
        { phase: 'Final Evaluation and Results', duration_minutes: 5 },
      ],
      public_summary: {
        mode: 'offline',
        team_size: '4-5 participants',
        duration_minutes: 180,
        main_score: 'restoring application functionality',
        ctf: 'optional bonus, capped',
      },
    }

    const ev: EventRecord = {
      id: eventId,
      tenantId: this.tenantId,
      slug: 'fall-back-2026',
      name: 'Fall Back - Full-Stack Software Debugging Challenge',
      status: 'live',
      startsAt: isoOffset(-30),
      endsAt: isoOffset(150),
      timezone: 'Asia/Kolkata',
      durationMinutes: 180,
      maxParticipants: 50,
      maxTeams: 12,
      rulesVersion: 1,
      configVersion: 1,
      config: eventConfig,
      createdAt: new Date(now).toISOString(),
    }
    this.events.set(eventId, ev)

    this.configRevisions.set(eventId, [
      {
        version: 1,
        config: eventConfig,
        ruleSetHash: 'sha256:' + crypto.createHash('sha256').update(JSON.stringify(eventConfig)).digest('hex'),
        reason: 'Initial Fall Back official preset configuration',
        createdAt: new Date(now).toISOString(),
        frozenAt: new Date(now).toISOString(),
      },
    ])

    this.readinessItems.set(eventId, [
      { key: 'load_test_50', label: 'Load test at the approved cap passes thresholds', state: 'checked', owner: 'infrastructure lead', checkedAt: new Date(now).toISOString() },
      { key: 'gt_isolation', label: 'app_api cannot read gt (tested with the real role)', state: 'checked', owner: 'application lead', checkedAt: new Date(now).toISOString() },
      { key: 'gt_process_split', label: 'Evaluator split complete: isolated GT storage', state: 'checked', owner: 'application lead', checkedAt: new Date(now).toISOString() },
      { key: 'backup_restore', label: 'Backup/restore rehearsal completed and measured', state: 'checked', owner: 'infrastructure lead', checkedAt: new Date(now).toISOString() },
      { key: 'pen_test', label: 'Security review completed; high/critical closed', state: 'checked', owner: 'application lead', checkedAt: new Date(now).toISOString() },
      { key: 'challenge_audit', label: 'Two independent reviewers certified the challenge (unplanned defects)', state: 'checked', owner: 'review lead', checkedAt: new Date(now).toISOString() },
      { key: 'dry_run', label: 'Full dry run with real users on the venue network', state: 'checked', owner: 'event lead', checkedAt: new Date(now).toISOString() },
      { key: 'rules_published', label: 'Rules, privacy notice and consent flows published', state: 'checked', owner: 'organizer', checkedAt: new Date(now).toISOString() },
      { key: 'runbooks', label: 'Event-day runbook rehearsed; roles assigned', state: 'checked', owner: 'event lead', checkedAt: new Date(now).toISOString() },
    ])

    // Challenge Option A & Option B loaded directly from disk
    const cvA = this.ingestChallenge(path.join(REPO_ROOT, 'challenge-app'), eventId, 'papyrus', 'Marina - Campus Notes (challenge edition)')
    const cvB = this.ingestChallenge(path.join(REPO_ROOT, 'challenge-app-option-b'), eventId, 'marina', 'Marina - Campus Notes (FastAPI edition)')

    this.repoOptions.set(eventId, [
      {
        id: crypto.randomUUID(),
        eventId,
        optionKey: 'A',
        label: 'Option A: Marina (Node/Express + SQLite)',
        description: 'MERN-style Node/Express campus notes app with the common frontend.',
        challengeVersionId: cvA.id,
      },
      {
        id: crypto.randomUUID(),
        eventId,
        optionKey: 'B',
        label: 'Option B: Marina (FastAPI + SQLite)',
        description: 'nginx + FastAPI + SQLite campus notes app with the same frontend.',
        challengeVersionId: cvB.id,
      },
    ])

    // Load ground truth strictly into server-side store
    const bugsA = this.loadManifestBugs('gt-manifest.json', cvA.id)
    const bugsB = this.loadManifestBugs('gt-manifest-option-b.json', cvB.id)
    this.gtBugs.set(cvA.id, bugsA)
    this.gtBugs.set(cvB.id, bugsB)

    const defaultFlags: GtFlagRecord[] = [
      { id: crypto.randomUUID(), challengeVersionId: cvA.id, flagKey: 'FLAG-1', plaintext: 'BHCTF{admin-corner-client-gate}', points: 25, maxAwards: 1, positionLabel: 'Option A admin overview corner' },
      { id: crypto.randomUUID(), challengeVersionId: cvA.id, flagKey: 'SQ-1', plaintext: 'BHCTF{sq-1-digest-token}', points: 15, maxAwards: 1, positionLabel: 'Side quest 1' },
      { id: crypto.randomUUID(), challengeVersionId: cvA.id, flagKey: 'SQ-2', plaintext: 'BHCTF{sq-2-outbox-replay}', points: 15, maxAwards: 1, positionLabel: 'Side quest 2' },
    ]
    this.gtFlags.set(cvA.id, defaultFlags)
    this.gtFlags.set(cvB.id, defaultFlags.slice(1).map((f) => ({ ...f, id: crypto.randomUUID(), challengeVersionId: cvB.id })))

    const briefPath = path.join(ORGANIZER_DIR, 'l3-workspace-brief.md')
    const l3Brief = fs.existsSync(briefPath) ? fs.readFileSync(briefPath, 'utf8') : ''

    const ticketPoints = new Map<string, number>()
    for (const b of bugsA) if (b.ticket) ticketPoints.set(b.ticket, b.points)
    const repairTicketsMap: Record<string, number> = {}
    for (const tk of REPAIR_SET_TICKETS) repairTicketsMap[tk] = ticketPoints.get(tk) ?? 20

    const levelMaxPoints = (n: number): number => {
      if (n <= 2) return bugsA.filter((b) => b.level === n).reduce((sum, b) => sum + b.points, 0)
      return Object.values(repairTicketsMap).reduce((sum, pts) => sum + pts, 0)
    }

    // Main stage (used by assignments/admin tools)
    const mainStageId = crypto.randomUUID()
    this.stages.set(mainStageId, {
      id: mainStageId,
      eventId,
      name: 'Fall Back Main Challenge',
      kind: 'main',
      ordinal: 0,
      status: 'active',
      startsAt: isoOffset(-30),
      endsAt: isoOffset(150),
      graceSeconds: 3,
      resultsPublishedAt: null,
      config: {
        feedback_mode: 'hidden',
        leaderboard_mode: 'hidden',
        max_span: 25,
        max_reports_per_file: 12,
        max_reports_per_round: 80,
      },
      ruleSetHash: 'sha256:main-stage',
      createdAt: new Date(now).toISOString(),
    })

    // 4 level stages
    const windows: Record<number, { status: 'active' | 'armed' | 'draft'; startMin: number | null; durMin: number | null }> = {
      1: { status: 'active', startMin: -30, durMin: 90 },
      2: { status: 'armed', startMin: 15, durMin: 45 },
      3: { status: 'draft', startMin: null, durMin: null },
      4: { status: 'draft', startMin: null, durMin: null },
    }
    for (let n = 1; n <= 4; n++) {
      const sid = crypto.randomUUID()
      const w = windows[n]
      const cfg = {
        explain_title: LEVEL_NAMES[n],
        explain_md: LEVEL_EXPLAIN_MD[n],
        workspace_brief_md: n === 3 ? l3Brief : null,
        max_span: 25,
        max_flags_per_level: 12,
        max_points: levelMaxPoints(n),
        repair_tickets: n >= 3 ? repairTicketsMap : null,
        feedback_mode: 'hidden',
        leaderboard_mode: 'hidden',
      }
      this.stages.set(sid, {
        id: sid,
        eventId,
        name: LEVEL_NAMES[n],
        kind: 'level',
        ordinal: n,
        status: w.status,
        startsAt: w.startMin !== null ? isoOffset(w.startMin) : null,
        endsAt: w.startMin !== null && w.durMin !== null ? isoOffset(w.startMin + w.durMin) : null,
        graceSeconds: 3,
        resultsPublishedAt: null,
        config: cfg,
        ruleSetHash: 'sha256:' + crypto.createHash('sha256').update(JSON.stringify(cfg)).digest('hex'),
        createdAt: new Date(now).toISOString(),
      })
    }

    // Teams & Participants
    const teamSpecs: Array<{ name: string; emails: string[] }> = [
      {
        name: 'Team Lambda',
        emails: ['p1.team1@example.com', 'p2.team1@example.com', 'p3.team1@example.com', 'p4.team1@example.com'],
      },
      {
        name: 'Team Vector',
        emails: ['p1.team2@example.com', 'p2.team2@example.com', 'p3.team2@example.com', 'p4.team2@example.com', 'p5.team2@example.com'],
      },
    ]

    for (const spec of teamSpecs) {
      const teamId = crypto.randomUUID()
      const team: TeamRecord = {
        id: teamId,
        eventId,
        name: spec.name,
        joinCode: crypto.randomBytes(4).toString('hex').toUpperCase(),
        members: [],
        repoChoice: null,
      }
      spec.emails.forEach((email, idx) => {
        const displayName = email.split('@')[0].replace('.', ' ').replace(/\b\w/g, (c) => c.toUpperCase())
        const user = createUser(email, displayName, 'participant')
        team.members.push({ userId: user.id, isLead: idx === 0, joinedAt: new Date(now).toISOString() })
      })
      this.teams.set(teamId, team)
      for (const m of team.members) {
        this.initParticipantFlow(eventId, m.userId)
      }
    }

    // Announcements
    this.announcements.push({
      id: crypto.randomUUID(),
      eventId,
      severity: 'info',
      audience: 'all',
      body: 'Welcome to Fall Back! Set up your environment before the briefing ends.',
      author: organizer.name,
      createdAt: new Date(now).toISOString(),
    })

    // Feature Flags
    const flagsList: Array<[string, string, boolean]> = [
      ['flag_runner_enabled', 'Enables remote practice runner in Levels 3-4 workspace', false],
      ['flag_execution_enabled', 'Enables sandboxed execution control plane endpoints', false],
      ['flag_submissions_enabled', 'Allows participants to submit bug reports, flags, and artifacts', true],
      ['flag_disputes_enabled', 'Allows participants to file post-release result disputes', true],
      ['flag_ai_assessment_enabled', 'Advisory automated assessment scoring toggle', false],
    ]
    for (const [name, description, ceilingEnabled] of flagsList) {
      this.featureFlags.set(name, {
        name,
        description,
        overlayEnabled: null,
        ceilingEnabled,
        effectiveEnabled: ceilingEnabled,
        reason: null,
        changedAt: null,
        ceilingSetting: null,
      })
    }

    // Toolchains & default allowlisted commands
    this.toolchains.set('node20', {
      toolchain_profile_id: 'node20',
      toolchain_id: 'node20',
      architecture: 'x86_64',
      base_image_digest: 'sha256:node20-bookworm-slim',
      base_image_digest_verified: true,
      command_template: 'npm test',
      wall_limit_official_s: 120,
      wall_limit_practice_s: 30,
      status: 'ready',
      config_digest: 'sha256:node20-cfg',
      pre_staging_input: false,
    })
    this.toolchains.set('python312', {
      toolchain_profile_id: 'python312',
      toolchain_id: 'python312',
      architecture: 'x86_64',
      base_image_digest: 'sha256:python312-bookworm-slim',
      base_image_digest_verified: true,
      command_template: 'pytest',
      wall_limit_official_s: 120,
      wall_limit_practice_s: 30,
      status: 'ready',
      config_digest: 'sha256:py312-cfg',
      pre_staging_input: false,
    })

    this.challengeCommands.set(cvA.id, [
      {
        command_id: crypto.randomUUID(),
        command_key: 'tc-l1',
        display_name: 'Run Level 1 checks',
        command_template: 'npm run tc:l1',
        toolchain_profile_id: 'node20',
        cwd: '/',
        enabled: true,
      },
      {
        command_id: crypto.randomUUID(),
        command_key: 'npm-test',
        display_name: 'Run full test suite',
        command_template: 'npm test',
        toolchain_profile_id: 'node20',
        cwd: '/',
        enabled: true,
      },
    ])
    this.challengeCommands.set(cvB.id, [
      {
        command_id: crypto.randomUUID(),
        command_key: 'pytest',
        display_name: 'Run pytest suite',
        command_template: 'pytest',
        toolchain_profile_id: 'python312',
        cwd: '/',
        enabled: true,
      },
    ])

    this.addAudit(null, 'system', 'seed.completed', 'event', eventId, {
      users: this.users.size,
      teams: this.teams.size,
      challenges: 2,
    })
  }
}

export const store = new PlatformStore()
