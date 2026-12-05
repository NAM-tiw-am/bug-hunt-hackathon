import { NavLink, Link, Outlet, Navigate, useLocation, useNavigationType } from 'react-router-dom'
import { useEffect, type ReactNode } from 'react'
import { useAuth, homePathFor } from '../lib/auth'
import { useScrollReveal } from '../lib/useScrollReveal'
import { Button, LoadingShell, Panel, Chip } from '../ui/components'
import { ShieldIcon } from '../ui/icons'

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
const NAV: Record<string, { to: string; label: string; roles: string[] }[]> = {
  '/app': [
    { to: '/dashboard', label: 'Dashboard', roles: ['participant'] },
    { to: '/app/submissions', label: 'Submissions', roles: ['participant'] },
    { to: '/app/results', label: 'Results', roles: ['participant'] },
    { to: '/app/leaderboard', label: 'Leaderboard', roles: ['participant'] },
    { to: '/app/account', label: 'Account', roles: ['participant'] },
  ],
}

export function ConsoleShell({ area, children, aside }: { area: '/app'; children: ReactNode; aside?: ReactNode }) {
  const { user, logout } = useAuth()
  const items = NAV[area] ?? []
  return (
    <div>
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="topbar">
        <div className="wrap-wide topbar-inner">
          <Wordmark />
          <nav className="topnav" aria-label="Participant console">
            {items.map((i) => (
              <NavLink key={i.to} to={i.to} end={i.to === area}>
                {i.label}
              </NavLink>
            ))}
            {user && (
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, marginLeft: 8 }}>
                <Chip tone="muted" title={`Signed in as ${user.email}`}>
                  {roleLabel(user.role)}
                </Chip>
                <Button size="sm" onClick={() => void logout()}>
                  Sign out
                </Button>
              </span>
            )}
          </nav>
        </div>
      </header>
      <main id="main" className="wrap-wide page" tabIndex={-1}>
        {aside}
        {children}
      </main>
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
