import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ApiRequestError } from '../lib/api'
import { countdownPhase, fmtCountdown, fmtPoints, type CountdownPhase } from '../lib/format'
import { AlertTriangleIcon, CheckIcon, ClockIcon, CrossIcon, MagnifierIcon } from './icons'

/* ---------------- chips and stamps ---------------- */

export type Tone = 'muted' | 'signal' | 'ok' | 'warn' | 'danger' | 'info'

const TONE_CLASS: Record<Tone, string> = {
  muted: 'chip-tone-muted',
  signal: 'chip-tone-signal',
  ok: 'chip-tone-ok',
  warn: 'chip-tone-warn',
  danger: 'chip-tone-danger',
  info: 'chip-tone-info',
}

export function Chip({
  tone = 'muted',
  size = 'sm',
  children,
  title,
}: {
  tone?: Tone
  size?: 'sm' | 'lg'
  children: ReactNode
  title?: string
}) {
  return (
    <span className={`chip ${TONE_CLASS[tone]} ${size === 'lg' ? 'chip-lg' : ''}`} title={title}>
      {children}
    </span>
  )
}

/** Status word -> tone map used everywhere so the same status never changes color. */
const STATUS_TONES: Record<string, Tone> = {
  draft: 'muted',
  sealed: 'info',
  armed: 'signal',
  active: 'signal',
  live: 'signal',
  ready: 'ok',
  configured: 'info',
  paused: 'warn',
  ended: 'info',
  evaluating: 'info',
  released: 'ok',
  final: 'ok',
  closed: 'muted',
  finalized: 'muted',
  archived: 'muted',
  hidden: 'muted',
  frozen: 'info',
  public: 'ok',
  received: 'info',
  pending: 'warn',
  open: 'signal',
  claimed: 'info',
  decided: 'ok',
  checked: 'ok',
  unchecked: 'warn',
  na: 'muted',
  up: 'ok',
  down: 'danger',
  ok: 'ok',
  failed: 'danger',
  enabled: 'ok',
  upheld: 'ok',
  rejected: 'danger',
  disputed: 'warn',
  rejected_auto: 'danger',
  duplicate: 'muted',
  in_review: 'info',
  needs_review: 'warn',
  matched_auto: 'ok',
  // Incident lifecycle (Malpractice / admin_malpractice STATUS_TRANSITIONS);
  // previously all rendered muted (round 3, nit 12).
  new: 'warn',
  under_review: 'info',
  confirmed: 'danger',
  dismissed: 'muted',
  action_taken: 'ok',
}

export function StatusChip({ value, size = 'sm' }: { value: string | null | undefined; size?: 'sm' | 'lg' }) {
  if (!value) return <Chip tone="muted" size={size}>UNKNOWN</Chip>
  return (
    <Chip tone={STATUS_TONES[value] ?? 'muted'} size={size} title={`Status: ${value}`}>
      {value.replaceAll('_', ' ')}
    </Chip>
  )
}

/* ---------------- panel ---------------- */

/**
 * Wrong-portal gate (review-audit round 1): one predicate decides which
 * treatment an error gets on BOTH sign-in pages, so the two gates can never
 * drift apart (the previous copy-pasted conditions could silently render
 * neither the notice nor the banner for a non-ApiRequestError carrying the
 * code).
 */
export function isWrongPortal(error: unknown): error is ApiRequestError {
  return error instanceof ApiRequestError && error.code === 'AUTH_WRONG_PORTAL'
}

export function PortalHandoffNotice({ error }: { error: ApiRequestError }) {
  // PR #71 review finding 4: the server answers a VALID credential whose role
  // the portal does not serve with 403 AUTH_WRONG_PORTAL and points at the
  // portal that owns the account (details.portal / details.portal_url). This
  // notice renders that handoff as navigation guidance, not a failure: the
  // credentials were correct, they just belong to the other origin. Kept
  // portal-generic on purpose so the participant artifact carries no
  // staff-route literals; the wording and the URL come from the server.
  // Scheme allowlist (review R-X): React 19 already neutralizes javascript:
  // URLs in href, but the notice renders a SERVER-provided value, so it must
  // not rely on the framework alone - only absolute http(s) URLs become
  // links; anything else (or an absent value) degrades to the guidance text.
  const rawPortalUrl = typeof error.details?.portal_url === 'string' ? (error.details.portal_url as string) : ''
  let portalUrl = ''
  try {
    const parsed = new URL(rawPortalUrl)
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') portalUrl = rawPortalUrl
  } catch {
    portalUrl = ''
  }
  return (
    <div className="banner banner-tone-info" role="status">
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <MagnifierIcon size={15} />
        <span className="banner-title">Wrong portal</span>
      </div>
      <div className="small">{error.serverMessage}</div>
      {portalUrl ? (
        <div className="small">
          Continue at{' '}
          <a className="mono" href={portalUrl} rel="noopener noreferrer">
            {portalUrl}
          </a>
          .
        </div>
      ) : (
        <div className="small muted">Ask an organizer for the address of the correct sign-in portal.</div>
      )}
      <div className="banner-code">code: {error.code}</div>
    </div>
  )
}

export function Panel({
  exhibit,
  title,
  actions,
  children,
  className = '',
  bodyClassName = 'panel-body',
  as = 'section',
  ariaLabel,
}: {
  exhibit?: string
  title?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  bodyClassName?: string
  as?: 'section' | 'div' | 'article' | 'aside'
  ariaLabel?: string
}) {
  const Tag = as
  return (
    <Tag className={`panel ${className}`} aria-label={ariaLabel}>
      {(title !== undefined || actions !== undefined || exhibit !== undefined) && (
        <div className="panel-head">
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' }}>
            {exhibit && <span className="exhibit-num">{exhibit}</span>}
            {title !== undefined && <span className="overline" style={{ color: 'var(--paper)' }}>{title}</span>}
          </div>
          {actions && <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>{actions}</div>}
        </div>
      )}
      <div className={bodyClassName}>{children}</div>
    </Tag>
  )
}

/* ---------------- buttons ---------------- */

/**
 * Buttons require an accessible name. When the visible content is icon-only
 * (or the visible label is ambiguous), pass `ariaLabel`; it falls back to
 * `title` so icon-only controls are never nameless for screen readers.
 */
function accessibleName(ariaLabel: string | undefined, title: string | undefined, children: ReactNode): string | undefined {
  if (ariaLabel) return ariaLabel
  if (title) return title
  if (typeof children === 'string' && children.trim()) return undefined // visible text is the name
  return undefined
}

export function Button({
  variant = 'ghost',
  size = 'md',
  type = 'button',
  disabled,
  onClick,
  children,
  title,
  ariaLabel,
  ariaPressed,
  style,
}: {
  variant?: 'primary' | 'ghost' | 'danger'
  size?: 'md' | 'sm'
  type?: 'button' | 'submit' | 'reset'
  disabled?: boolean
  onClick?: () => void
  children: ReactNode
  title?: string
  ariaLabel?: string
  /** Present for toggle buttons; mirrors the visual pressed state. */
  ariaPressed?: boolean
  style?: React.CSSProperties
}) {
  const label = accessibleName(ariaLabel, title, children)
  return (
    <button
      type={type}
      disabled={disabled}
      onClick={onClick}
      title={title}
      aria-label={label}
      aria-pressed={ariaPressed}
      style={style}
      className={`btn ${variant === 'primary' ? 'btn-primary' : ''} ${variant === 'danger' ? 'btn-danger' : ''} ${size === 'sm' ? 'btn-sm' : ''}`}
    >
      {children}
    </button>
  )
}

/** Two-step inline confirm: first click arms, second click fires. */
export function ConfirmButton({
  label,
  confirmLabel = 'Confirm',
  onConfirm,
  variant = 'ghost',
  disabled,
  title,
}: {
  label: ReactNode
  confirmLabel?: string
  onConfirm: () => void
  variant?: 'primary' | 'ghost' | 'danger'
  disabled?: boolean
  title?: string
}) {
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    if (!armed) return
    const t = window.setTimeout(() => setArmed(false), 6000)
    return () => window.clearTimeout(t)
  }, [armed])
  if (!armed) {
    return (
      <Button variant={variant} size="sm" disabled={disabled} title={title} onClick={() => setArmed(true)}>
        {label}
      </Button>
    )
  }
  return (
    <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
      <Button variant={variant === 'ghost' ? 'primary' : variant} size="sm" onClick={() => { setArmed(false); onConfirm() }}>
        {confirmLabel}
      </Button>
      <Button variant="ghost" size="sm" onClick={() => setArmed(false)}>
        Cancel
      </Button>
    </span>
  )
}

/* ---------------- fields ---------------- */

export function Field({
  label,
  htmlFor,
  hint,
  error,
  required,
  children,
}: {
  label: string
  htmlFor: string
  hint?: ReactNode
  error?: string | null
  required?: boolean
  children: ReactNode
}) {
  return (
    <div className="field">
      <label className="field-label" htmlFor={htmlFor}>
        {label} {required && <span className="req" aria-hidden="true">*</span>}
      </label>
      {children}
      {hint && <div className="field-hint">{hint}</div>}
      {error && <div className="field-error" role="alert">{error}</div>}
    </div>
  )
}

/* ---------------- states ---------------- */

export function EmptyState({ title, note, action }: { title: string; note?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty-state">
      <MagnifierIcon size={22} strokeWidth={1.25} aria-hidden="true" />
      <div className="mono">{title}</div>
      {note && <div className="small" style={{ maxWidth: '52ch' }}>{note}</div>}
      {action}
    </div>
  )
}

export function LoadingShell({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="loading-shell" role="status" aria-live="polite">
      <span>{label}</span>
    </div>
  )
}

export function LoadingLine({ label = 'Loading' }: { label?: string }) {
  return (
    <span className="loading-inline" role="status" aria-live="polite">
      {label}
    </span>
  )
}

/** Skeleton placeholder for content areas still awaiting their first payload. */
export function Skeleton({
  lines = 3,
  label = 'Loading content',
  className = '',
}: {
  lines?: number
  label?: string
  className?: string
}) {
  return (
    <div className={`skeleton ${className}`} role="status" aria-live="polite" aria-label={label}>
      {Array.from({ length: Math.max(1, lines) }, (_, i) => (
        <span key={i} className="skeleton-line" aria-hidden="true" style={{ width: `${88 - i * 18}%` }} />
      ))}
    </div>
  )
}

/**
 * Inline error state for content areas (REM-054). Complements ErrorBanner
 * (full banner) with the same aria semantics but a lighter footprint for
 * small regions; falls back to a generic message for unknown shapes.
 */
export function ErrorState({
  error,
  note,
  onRetry,
}: {
  error: unknown
  note?: string
  onRetry?: () => void
}) {
  const isErr = error instanceof ApiRequestError
  const message = isErr ? error.serverMessage : 'Something went wrong while loading this view.'
  const code = isErr ? error.code : 'UNKNOWN'
  return (
    <div className="empty-state" role="alert">
      <CrossIcon size={22} strokeWidth={1.25} style={{ color: 'var(--danger)' }} />
      <div className="mono">{note ?? 'Could not load this section'}</div>
      <div className="small" style={{ maxWidth: '52ch' }}>{message}</div>
      <div className="mono small muted">code: {code}</div>
      {onRetry && <Button size="sm" onClick={onRetry}>Retry</Button>}
    </div>
  )
}

export function ErrorBanner({
  error,
  title = 'Request failed',
  onRetry,
}: {
  error: unknown
  title?: string
  onRetry?: () => void
}) {
  const isErr = error instanceof ApiRequestError
  const network = isErr && error.network
  const code = isErr ? error.code : 'UNKNOWN'
  const message = isErr ? error.serverMessage : 'Something went wrong while loading this view.'
  const requestId = isErr ? error.requestId : ''
  return (
    <div className={`banner ${network ? 'banner-tone-warn' : 'banner-tone-danger'}`} role="alert">
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <AlertTriangleIcon size={15} />
        <span className="banner-title">{network ? 'Connection problem' : title}</span>
      </div>
      <div className="small">{message}</div>
      <div className="banner-code">
        code: {code}
        {requestId ? ` · request: ${requestId}` : ''}
      </div>
      {onRetry && (
        <div>
          <Button size="sm" onClick={onRetry}>
            Retry
          </Button>
        </div>
      )}
    </div>
  )
}

/* ---------------- countdown ---------------- */

/** 1 Hz tick; consumers compute from a stored server-clock offset. */
export function useNowTick(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), intervalMs)
    return () => window.clearInterval(id)
  }, [intervalMs])
  return now
}

export function CountdownTimer({
  targetMs,
  nowMs,
  label,
  prefix,
}: {
  targetMs: number | null
  nowMs: number
  label?: string
  prefix?: string
}) {
  const msLeft = targetMs === null ? null : targetMs - nowMs
  const phase: CountdownPhase = countdownPhase(msLeft)
  const text = phase === 'expired' ? '00:00:00' : fmtCountdown(msLeft)
  const announced = useRef<CountdownPhase>('idle')
  const [announce, setAnnounce] = useState('')

  useEffect(() => {
    if (phase === 'warning' && announced.current !== 'warning') {
      announced.current = 'warning'
      setAnnounce('10 minutes remaining')
    } else if (phase === 'critical' && announced.current !== 'critical') {
      announced.current = 'critical'
      setAnnounce('2 minutes remaining')
    } else if (phase === 'expired' && announced.current !== 'expired') {
      announced.current = 'expired'
      setAnnounce('Time is up')
    }
  }, [phase])

  const cls = phase === 'critical' ? 'countdown-critical pulse' : phase === 'warning' ? 'countdown-warn pulse' : ''

  return (
    <div style={{ display: 'grid', gap: 4 }}>
      {label && <span className="overline">{label}</span>}
      <span
        className={`countdown ${cls}`}
        style={{ fontSize: 'clamp(1.6rem, 4vw, 2.4rem)' }}
        role="timer"
        aria-label={`${prefix ?? ''}${text} remaining`.trim()}
      >
        {prefix}
        {text}
      </span>
      <span className="sr-only" aria-live="polite">
        {announce}
      </span>
    </div>
  )
}

/* ---------------- plain markdown-as-text renderer ---------------- */

/**
 * Renders the rules document as styled PLAIN text: headings, bullet lists,
 * numbered lines and paragraphs. Never builds HTML from the source string.
 */
export function PlainMarkdown({ text }: { text: string }) {
  const blocks = useMemo(() => {
    const lines = text.replaceAll('\r\n', '\n').split('\n')
    type Block =
      | { type: 'h1' | 'h2' | 'p'; text: string }
      | { type: 'ul'; items: string[] }
    const out: Block[] = []
    let bullets: string[] = []
    const flushBullets = () => {
      if (bullets.length > 0) {
        out.push({ type: 'ul', items: bullets })
        bullets = []
      }
    }
    for (const raw of lines) {
      const line = raw.trimEnd()
      const trimmed = line.trim()
      if (trimmed.startsWith('# ')) {
        flushBullets()
        out.push({ type: 'h1', text: trimmed.slice(2).trim() })
      } else if (trimmed.startsWith('## ')) {
        flushBullets()
        out.push({ type: 'h2', text: trimmed.slice(3).trim() })
      } else if (trimmed.startsWith('### ')) {
        flushBullets()
        out.push({ type: 'h2', text: trimmed.slice(4).trim() })
      } else if (trimmed.startsWith('- ') || trimmed.startsWith('* ')) {
        bullets.push(trimmed.slice(2).trim())
      } else if (trimmed.length === 0) {
        flushBullets()
      } else {
        flushBullets()
        out.push({ type: 'p', text: trimmed })
      }
    }
    flushBullets()
    return out
  }, [text])

  return (
    <div className="rules-text">
      {blocks.map((b, i) => {
        if (b.type === 'h1') return <h1 key={i}>{b.text}</h1>
        if (b.type === 'h2') return <h2 key={i}>{b.text}</h2>
        if (b.type === 'ul')
          return (
            <ul key={i}>
              {b.items.map((item, j) => (
                <li key={j}>{item}</li>
              ))}
            </ul>
          )
        return <p key={i}>{b.text}</p>
      })}
    </div>
  )
}

/* ---------------- data rows ---------------- */

export function KVRow({ k, v, mono = true }: { k: string; v: ReactNode; mono?: boolean }) {
  return (
    <div className="kv-row">
      <span className="kv-key">{k}</span>
      <span className="kv-val" style={mono ? undefined : { fontFamily: 'var(--font-ui)' }}>
        {v}
      </span>
    </div>
  )
}

/** Numbered case-file section heading: "01 / THE BRIEF". */
export function SectionHeading({ num, title, note }: { num: string; title: string; note?: ReactNode }) {
  return (
    <div style={{ display: 'flex', alignItems: 'baseline', gap: 14, flexWrap: 'wrap', borderTop: '1px solid var(--line)', paddingTop: 18 }}>
      <span className="exhibit-num" style={{ fontSize: 13 }}>{num}</span>
      <h2 className="display" style={{ margin: 0 }}>{title}</h2>
      {note && <span className="overline">{note}</span>}
    </div>
  )
}

/** Readiness row with a plain check or cross mark, never color alone. */
export function CheckRow({
  ok,
  label,
  detail,
  action,
}: {
  ok: boolean | null
  label: string
  detail?: ReactNode
  action?: ReactNode
}) {
  return (
    <div className="kv-row" style={{ alignItems: 'flex-start' }}>
      <span style={{ display: 'flex', gap: 10, alignItems: 'flex-start', minWidth: 0 }}>
        {ok === null ? (
          <ClockIcon size={15} className="muted" />
        ) : ok ? (
          <CheckIcon size={15} style={{ color: 'var(--ok)', marginTop: 3 }} />
        ) : (
          <CrossIcon size={15} style={{ color: 'var(--danger)', marginTop: 3 }} />
        )}
        <span>
          <span style={{ display: 'block' }}>{label}</span>
          {detail && <span className="muted small" style={{ display: 'block' }}>{detail}</span>}
        </span>
      </span>
      {action && <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}>{action}</span>}
    </div>
  )
}

/* ---------------- arena-shaped primitives (looksWant) ----------------
   Composition shapes recovered from the pre-101 workspace prototype and
   re-expressed against real server data and the doctrine tokens. These are
   layout primitives only: every value a page passes in comes from a
   server query, never from a fixture. */

/**
 * Console page header: mono overline eyebrow, display-serif title, one-line
 * lede, and an optional right-aligned chip/action row (the arena page head
 * arrangement, restyled on tokens).
 */
export function PageHeader({
  eyebrow,
  title,
  lede,
  chips,
}: {
  eyebrow: string
  title: string
  lede?: ReactNode
  chips?: ReactNode
}) {
  return (
    <header className="page-head">
      <div className="page-head__main">
        <div className="overline">{eyebrow}</div>
        <h1 className="display page-head__title">{title}</h1>
        {lede !== undefined && <p className="page-head__lede">{lede}</p>}
      </div>
      {chips !== undefined && <div className="page-head__chips">{chips}</div>}
    </header>
  )
}

/** Label-over-value datum with an optional tone and sub-line (arena Stat). */
export function Stat({
  label,
  value,
  sub,
  tone,
}: {
  label: string
  value: ReactNode
  sub?: ReactNode
  tone?: Tone
}) {
  return (
    <div className="stat">
      <span className="stat__label">{label}</span>
      <span className={`stat__value ${tone ? `stat-tone-${tone}` : ''}`}>{value}</span>
      {sub !== undefined && <span className="stat__sub">{sub}</span>}
    </div>
  )
}

/** Responsive auto-fit row of Stat datums (arena stat grid). */
export function StatGrid({ children, ariaLabel }: { children: ReactNode; ariaLabel?: string }) {
  return (
    <div className="stat-grid" aria-label={ariaLabel}>
      {children}
    </div>
  )
}

/**
 * Hairline meter for a real value-over-total ratio (arena Progress). The
 * ratio is computed from props the page derives from server payloads; the
 * bar pairs its fill with an aria label so the value is never color alone.
 */
export function Progress({
  value,
  total,
  tone = 'signal',
  label,
}: {
  value: number
  total: number
  tone?: 'signal' | 'ok' | 'warn' | 'info'
  label?: string
}) {
  const pct = total > 0 ? Math.min(100, Math.max(0, Math.round((value / total) * 100))) : 0
  return (
    <div
      className={`progress progress-tone-${tone}`}
      role="progressbar"
      aria-valuenow={value}
      aria-valuemin={0}
      aria-valuemax={total > 0 ? total : undefined}
      aria-label={label}
    >
      <div className="progress__fill" style={{ width: `${pct}%` }} />
    </div>
  )
}

/**
 * Underline tab row (arena Tabs). Fully keyboard-operable buttons with
 * tablist/tab semantics; `disabled` entries render inert with their label
 * intact so a locked tab still communicates why.
 */
export function Tabs<T extends string>({
  tabs,
  active,
  onChange,
  ariaLabel,
}: {
  tabs: Array<{ id: T; label: string; disabled?: boolean }>
  active: T
  onChange: (id: T) => void
  ariaLabel: string
}) {
  return (
    <div className="tabs" role="tablist" aria-label={ariaLabel}>
      {tabs.map((tab) => (
        <button
          key={tab.id}
          type="button"
          role="tab"
          aria-selected={active === tab.id}
          className={`tab ${active === tab.id ? 'is-active' : ''}`}
          disabled={tab.disabled}
          onClick={() => onChange(tab.id)}
        >
          {tab.label}
        </button>
      ))}
    </div>
  )
}

/**
 * Top-of-board place cards for the leading rows of a published snapshot
 * (arena podium composition). Pure presentation: rank, team name, and score
 * render verbatim from the server rows; the own-team card is marked with a
 * text badge, never color alone.
 */
export function Podium({
  rows,
  myTeamId,
}: {
  rows: Array<{ team_id: string; team_name: string; rank: number; score: number }>
  myTeamId?: string
}) {
  if (rows.length === 0) return null
  return (
    <div className="podium">
      {rows.map((r) => (
        <div
          key={r.team_id}
          className={`podium__card ${r.rank === 1 ? 'is-place-1' : ''} ${r.team_id === myTeamId ? 'is-own' : ''}`}
        >
          <span className="podium__rank">RANK {r.rank}</span>
          <strong>{r.team_name}</strong>
          <span className="podium__score">
            {fmtPoints(r.score)}
            <small>pts</small>
          </span>
          {r.team_id === myTeamId && <span className="podium__you">Your team</span>}
        </div>
      ))}
    </div>
  )
}
