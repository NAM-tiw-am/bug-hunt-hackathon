import { NavLink, Link, Outlet, Navigate, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { useEffect, useState, type ReactNode } from 'react'
import { useAuth, homePathFor } from '../lib/auth'
import { useScrollReveal } from '../lib/useScrollReveal'
import { Button, Chip, LoadingLine, LoadingShell, Panel } from '../ui/components'
import {
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  ClockIcon,
  DashboardIcon,
  FlagIcon,
  LockIcon,
  ReceiptIcon,
  ShieldIcon,
  SubmitArrowIcon,
  TrophyIcon,
  UserIcon,
  type IconProps,
} from '../ui/icons'
import { isDoneStatus } from '../lib/api-levels'
import { countdownPhase, fmtCountdown } from '../lib/format'
import { deriveResume, useLevelsQuery, useProgressQuery, useStateQuery, useServerNow, useTeamQuery } from '../lib/event-session'

// REM-002 Wave 4 (WAVE_PLAN §8 amendment 7 / PLAN_REVIEW M4): this shared
// chrome ships in the PUBLIC participant artifact, so it carries
// PARTICIPANT-ONLY navigation. The reviewer/admin nav lives in
// src/staff/chrome.tsx (staff-only import graph) and the admin sidebar in
// src/admin/AdminShell.tsx.
//
// PR final R3 (reviewer 4 F-7) - what the CI participant-artifact scan
// (scripts/check_participant_bundle.sh) actually enforces on the built
// bytes: the module markers pages/admin, pages/review, AdminShell,
// GroundTruth, ground-truth, staff-main, StaffApp, admin.html, the API path
// markers /v1/review and /v1/admin (allowlist-gated), the SPA route markers
// /review and /admin, and sourceMappingURL. Do not add any of those here; do
// not add staff routes or labels - roleLabel's generic role names
// ('Reviewer'/'Organizer'/'Admin') are display strings, not routes, and stay
// allowed by policy.

export function Wordmark({ to = '/' }: { to?: string }) {
  return (
    <Link to={to} className="wordmark">
      BUG HUNT CTF
      <span className="wm-sub">Fall Back</span>
    </Link>
  )
}

export function roleLabel(role: string): string {
  if (role === 'participant') return 'Participant'
  if (role === 'reviewer') return 'Reviewer'
  if (role === 'organizer') return 'Organizer'
  if (role === 'admin') return 'Admin'
  return role
}

export function PublicLayout() {
  const { user } = useAuth()
  const location = useLocation()
  const navigationType = useNavigationType()

  useScrollReveal(location.pathname)

  // Scroll to top on push/replace navigations, unless heading to an anchor
  // hash. Back/forward (POP) keeps the browser's scroll restoration.
  // behavior:'instant' overrides the global html{scroll-behavior:smooth} so
  // the jump does not animate through the page on every route change.
  useEffect(() => {
    if (navigationType !== 'POP' && !location.hash) {
      window.scrollTo({ top: 0, behavior: 'instant' })
    }
  }, [location.pathname, location.hash, navigationType])

  return (
    <div>
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="topbar">
        <div className="wrap topbar-inner">
          <Wordmark />
          <nav className="topnav" aria-label="Site">
            <a href="/#how-it-works" className="hide-sm">How it works</a>
            <NavLink to="/rules">Rules</NavLink>
            {user ? (
              <NavLink to={homePathFor(user.role)}>Open console</NavLink>
            ) : (
              <NavLink to="/login">Sign in</NavLink>
            )}
          </nav>
        </div>
      </header>
      <main id="main" key={location.pathname} className="page-transition" tabIndex={-1}>
        <Outlet />
      </main>
      <SiteFooter />
    </div>
  )
}

export function SiteFooter() {
  return (
    <footer className="footer scroll-reveal">
      <div className="wrap footer-grid">
        <div>
          <div className="wordmark" style={{ marginBottom: 8 }}>
            BUG HUNT CTF <span className="wm-sub">Fall Back</span>
          </div>
          <p className="small">
            A full-stack debugging competition by the Software Development Club, VIT Bhopal University.
            Offline, on campus, 6 December 2026. Platform questions go to the organizers; good-faith
            reports of platform vulnerabilities are welcome under the safe-harbor notice in the rules.
          </p>
        </div>
        <div>
          <div className="overline" style={{ marginBottom: 8 }}>Coordinators</div>
          <p className="small" style={{ margin: 0 }}>
            Kalpesh Parashar
            <br />
            Aashish Prasad
            <br />
            <span className="muted">Faculty coordinator: Dr. Praveen Lalwani</span>
          </p>
        </div>
        <div>
          <div className="overline" style={{ marginBottom: 8 }}>Documents</div>
          <p className="small" style={{ margin: 0, display: 'grid', gap: 6 }}>
            <Link to="/rules">Competition rules</Link>
            <Link to="/privacy">Privacy notice</Link>
            <Link to="/terms">Terms of use</Link>
          </p>
        </div>
      </div>
    </footer>
  )
}

// Participant console navigation (the only nav in the shared chrome).
// OWNER DECISION (post-slice-7 review round): the FULL participant navigation
// is RESTORED exactly as it was before the split reduction - Dashboard,
// Submissions, Results, Leaderboard, Account - so the workspace /
// submissions / results / leaderboard flows are standing sidebar
// destinations again. What does NOT come back are the reviewer/admin entries
// of the pre-split NAV: they live in the staff-only chrome
// (src/staff/chrome.tsx + src/admin/AdminShell.tsx) because this module
// ships in the public participant artifact and the CI participant-bundle
// scan greps the built bytes for staff markers (/review and /admin SPA route
// markers included). Participants land on the server-driven dashboard; the
// demo arena prototype was removed from the module graph entirely (v3.6
// component 3), so no build path can route participants into sample data.
//
// looksWant restyle (docs/design/PARTICIPANT_CONSOLE_LOOKSWANT.md): the
// single topnav row becomes the arena-shaped application shell: a compact
// top bar (brand, event status, team identity, level chip, server-derived
// countdown, account avatar), a persistent sidebar (navigation, server
// progression list, event footnote), and an independently scrolled content
// region. NAV keeps the same five standing destinations and routes; the
// "Current level" entry above them navigates to the server-derived resume
// target (deriveResume over /v1/progress + /v1/levels), never to a
// hard-coded level. Every value the shell renders comes from a server
// query; the countdown derives from useServerNow plus /v1/state's
// ends_at_effective and never reads Date.now() bare.

type IconComponent = (props: IconProps) => ReactNode

const NAV: Record<string, Array<{ to: string; label: string; icon: IconComponent; roles: string[] }>> = {
  '/app': [
    { to: '/dashboard', label: 'Dashboard', icon: DashboardIcon, roles: ['participant'] },
    { to: '/app/submissions', label: 'Submissions', icon: SubmitArrowIcon, roles: ['participant'] },
    { to: '/app/results', label: 'Results', icon: ReceiptIcon, roles: ['participant'] },
    { to: '/app/leaderboard', label: 'Leaderboard', icon: TrophyIcon, roles: ['participant'] },
    { to: '/app/account', label: 'Account', icon: UserIcon, roles: ['participant'] },
  ],
}

function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean)
  if (parts.length === 0) return '?'
  const letters = parts.slice(0, 2).map((p) => p[0]?.toUpperCase() ?? '')
  return letters.join('') || '?'
}

/** Event status affordance in the top bar: text plus tone, never color alone. */
function EventStatusChip() {
  const stateQ = useStateQuery()
  const round = stateQ.data?.round ?? null
  if (round === null) return null
  if (round.paused) return <Chip tone="warn">Paused</Chip>
  if (round.status === 'active') {
    return (
      <span className="shell-live" title="The event round is running">
        <i />
        Live
      </span>
    )
  }
  return <Chip tone="muted">{round.status.replaceAll('_', ' ')}</Chip>
}

/** Compact level marker from the server pointer (null hides the chip). */
function LevelChip() {
  const progressQ = useProgressQuery()
  const pointer = progressQ.data?.pointer ?? null
  if (pointer === null) return null
  return <Chip tone="signal">Level {pointer.level_no}</Chip>
}

/**
 * Round countdown anchored to the server clock: useServerNow (a
 * /v1/time-derived offset estimate) minus /v1/state's ends_at_effective.
 * Never a bare Date.now() read; without a server estimate or a round window
 * it renders an explicit waiting state instead of guessing.
 */
function ShellCountdown() {
  const stateQ = useStateQuery()
  const nowMs = useServerNow()
  const round = stateQ.data?.round ?? null

  if (round === null) {
    return (
      <span className="shell-countdown shell-countdown--idle" title="The event schedule has not been published yet">
        Schedule pending
      </span>
    )
  }
  if (round.paused) {
    return (
      <span className="shell-countdown shell-countdown--paused" title="The event clock is paused by the organizers">
        Paused
      </span>
    )
  }
  const endMs = round.ends_at_effective === null ? null : new Date(round.ends_at_effective).getTime()
  // Two distinct idle causes get two distinct labels: without a deadline the
  // schedule is the missing fact; with one, the server-clock offset estimate
  // is still arriving. Never render a guessed time for either.
  if (endMs === null) {
    return (
      <span className="shell-countdown shell-countdown--idle" title="The server has not published a deadline for this round">
        No deadline published
      </span>
    )
  }
  if (nowMs === null) {
    return (
      <span className="shell-countdown shell-countdown--idle" title="Waiting for the server clock estimate">
        Syncing clock
      </span>
    )
  }
  const msLeft = endMs - nowMs
  const phase = countdownPhase(msLeft)
  const text = phase === 'expired' ? '00:00:00' : fmtCountdown(msLeft)
  const phaseLabel =
    phase === 'critical' ? 'final minutes' : phase === 'warning' ? 'closing soon' : phase === 'expired' ? 'time is up' : 'remaining'
  return (
    <span className={`shell-countdown shell-countdown--${phase}`} role="timer" title={`Round time ${phaseLabel}`} aria-label={`${text} ${phaseLabel}`}>
      <ClockIcon size={13} />
      {text}
      <small>{phaseLabel}</small>
    </span>
  )
}

function ShellTopbar({ user, onSignOut }: { user: ReturnType<typeof useAuth>['user']; onSignOut: () => void }) {
  const teamQ = useTeamQuery()
  const navigate = useNavigate()
  return (
    <header className="shell-topbar">
      <div className="shell-topbar__brand">
        <Wordmark to="/dashboard" />
        <EventStatusChip />
      </div>
      <div className="shell-topbar__meta">
        <span className="shell-meta-team" title={user ? `Signed in as ${user.email}` : undefined}>
          <strong>{teamQ.data?.team_name ?? 'Team pending'}</strong>
          <small>{user ? `${user.name} · ${roleLabel(user.role)}` : '\u00a0'}</small>
        </span>
        <LevelChip />
        <ShellCountdown />
        <button
          className="shell-avatar"
          aria-label="Open account page"
          title="Account"
          onClick={() => navigate('/app/account')}
        >
          {user ? initialsOf(user.name) : '?'}
        </button>
        <Button size="sm" onClick={onSignOut}>
          Sign out
        </Button>
      </div>
    </header>
  )
}

function ShellSidebar({
  navItems,
  collapsed,
  onToggle,
}: {
  navItems: Array<{ to: string; label: string; icon: IconComponent }>
  collapsed: boolean
  onToggle: () => void
}) {
  const levelsQ = useLevelsQuery()
  const progressQ = useProgressQuery()
  const navigate = useNavigate()
  const location = useLocation()
  const resume = deriveResume(progressQ.data, levelsQ.data)
  const pointer = progressQ.data?.pointer ?? null
  const levelActive = location.pathname.startsWith('/level/')
  // One source of truth for the five standing destinations; the special
  // "Current level" entry is spliced after the dashboard, mirroring the
  // arena's Overview/Current Level ordering.
  const [dashboardItem, ...restItems] = navItems
  return (
    <aside className={`shell-sidebar ${collapsed ? 'is-collapsed' : ''}`}>
      <div className="shell-sidebar__top">
        <span className="overline">Console</span>
        <button
          className="shell-icon-btn"
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-expanded={!collapsed}
          onClick={onToggle}
        >
          {collapsed ? <ChevronRightIcon size={14} /> : <ChevronLeftIcon size={14} />}
        </button>
      </div>

      <nav className="shell-nav" aria-label="Participant console">
        {dashboardItem !== undefined && (
          <NavLink
            to={dashboardItem.to}
            end
            className={({ isActive }) => `shell-nav__item ${isActive ? 'is-active' : ''}`}
            aria-label={dashboardItem.label}
            title={dashboardItem.label}
          >
            <dashboardItem.icon size={15} />
            <span>{dashboardItem.label}</span>
          </NavLink>
        )}
        {resume.target !== null ? (
          <NavLink
            to={resume.target}
            className={() => `shell-nav__item ${levelActive ? 'is-active' : ''}`}
            aria-label="Current level"
            title="Current level"
          >
            <FlagIcon size={15} />
            <span>Current level</span>
          </NavLink>
        ) : (
          <span
            className="shell-nav__item is-disabled"
            aria-disabled="true"
            title={resume.note ?? resume.label}
          >
            <FlagIcon size={15} />
            <span>Current level</span>
            <small>{resume.kind === 'completed' ? 'done' : resume.kind === 'pre_event' ? 'soon' : 'wait'}</small>
          </span>
        )}
        {restItems.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            className={({ isActive }) => `shell-nav__item ${isActive ? 'is-active' : ''}`}
            aria-label={item.label}
            title={item.label}
          >
            <item.icon size={15} />
            <span>{item.label}</span>
          </NavLink>
        ))}
      </nav>

      <div className="shell-sidebar__levels">
        <div className="overline">Progression</div>
        {levelsQ.data === undefined && <LoadingLine label="Loading levels" />}
        {(levelsQ.data?.levels ?? []).map((level) => {
          const open = level.gate_allowed
          const done = isDoneStatus(level.participant_status)
          const current = pointer !== null && pointer.level_no === level.level_no && pointer.node !== 'done'
          return (
            <button
              key={level.level_no}
              className={`shell-level-link ${current ? 'is-current' : ''} ${done ? 'is-completed' : ''} ${open ? '' : 'is-locked'}`}
              disabled={!open}
              title={open ? level.name : level.gate_reason}
              onClick={() => navigate(`/level/${level.level_no}/explain`)}
            >
              <span className="shell-level-link__no">{String(level.level_no).padStart(2, '0')}</span>
              <span className="shell-level-link__name">{level.name}</span>
              {done ? <CheckIcon size={12} className="is-done" /> : !open ? <LockIcon size={12} /> : null}
            </button>
          )
        })}
      </div>

      <div className="shell-sidebar__foot">
        <div className="overline">Event</div>
        <div className="shell-policy-mini">
          <ShieldIcon size={13} />
          Offline · 6 December 2026
        </div>
      </div>
    </aside>
  )
}

export function ConsoleShell({ area, children }: { area: '/app'; children: ReactNode }) {
  const { user, logout } = useAuth()
  // Seed from the viewport: below 1080px the CSS forces the icon rail, so the
  // toggle must announce collapsed at load or its state contradicts the view.
  const [collapsed, setCollapsed] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia('(max-width: 1080px)').matches : false,
  )
  const items = NAV[area] ?? []
  return (
    <div className="shell">
      <a className="skip-link" href="#main">Skip to content</a>
      <ShellTopbar user={user} onSignOut={() => void logout()} />
      <div className="shell-body">
        <ShellSidebar navItems={items} collapsed={collapsed} onToggle={() => setCollapsed(!collapsed)} />
        <main id="main" className="shell-main" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  )
}

/**
 * Route guard: waits for session restore, then enforces the role.
 * `loginPath` selects the sign-in page unauthenticated visitors are bounced
 * to: the participant app uses the default '/login'; the staff app passes
 * '/admin/login' (REM-002 Wave 4: two artifacts, one shared guard).
 */
export function RequireRole({
  roles,
  children,
  loginPath = '/login',
}: {
  roles: string[]
  children: ReactNode
  loginPath?: string
}) {
  const { user, status } = useAuth()
  const location = useLocation()

  if (status === 'loading') {
    return (
      <div>
        <div className="topbar">
          <div className="wrap topbar-inner">
            <Wordmark />
            <span className="loading-inline">Checking session</span>
          </div>
        </div>
        <LoadingShell label="Restoring session" />
      </div>
    )
  }

  if (!user) {
    return <Navigate to={loginPath} replace state={{ from: location.pathname }} />
  }

  if (!roles.includes(user.role)) {
    return (
      <div>
        <div className="topbar">
          <div className="wrap topbar-inner">
            <Wordmark />
            <nav className="topnav" aria-label="Site">
              <Link to={homePathFor(user.role)}>Open console</Link>
            </nav>
          </div>
        </div>
        <div className="wrap page">
          <Panel title="Access denied" exhibit="EX-403">
            <p>
              This console area is for {roles.join(' and ')} accounts. You are signed in as {user.email} with the{' '}
              {user.role} role.
            </p>
            <p className="muted small">
              Use the browser back button or the wordmark to return to the home page; staff consoles live on the separate staff portal, or sign out and sign in with
              the right account.
            </p>
          </Panel>
        </div>
      </div>
    )
  }

  return <>{children}</>
}

export function OfflineBanner({ onRetry, show }: { onRetry?: () => void; show: boolean }) {
  if (!show) return null
  return (
    <div className="banner banner-tone-warn" role="alert" style={{ marginBottom: 14 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <ShieldIcon size={15} />
        <span className="banner-title">Platform API unreachable</span>
      </div>
      <div className="small">Showing the last loaded data. Retry to refresh from the server.</div>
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
