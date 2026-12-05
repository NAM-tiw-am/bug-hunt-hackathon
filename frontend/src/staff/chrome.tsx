import { NavLink } from 'react-router-dom'
import type { ReactNode } from 'react'
import { Wordmark, roleLabel } from '../components/chrome'
import { useAuth } from '../lib/auth'
import { Button, Chip } from '../ui/components'

// STAFF-ONLY chrome (REM-002 Wave 4; WAVE_PLAN §8 amendment 7 / PLAN_REVIEW
// finding M4): the reviewer navigation lives here, in a module only the staff
// entry (src/StaffApp.tsx via src/staff-main.tsx) imports. It must NEVER move
// into src/components/chrome.tsx: that file ships in the public participant
// artifact, and the CI participant-bundle scan greps the built bytes for
// staff markers (/review links included).
//
// The admin console does not use this shell: src/admin/AdminShell.tsx owns
// the admin sidebar navigation (also staff-only code).

const REVIEW_NAV: { to: string; label: string }[] = [{ to: '/review', label: 'Review queue' }]

export function ReviewConsoleShell({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  const { user, logout } = useAuth()
  return (
    <div>
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="topbar">
        <div className="wrap-wide topbar-inner">
          <Wordmark to="/review" />
          <nav className="topnav" aria-label="Review console">
            {REVIEW_NAV.map((i) => (
              <NavLink key={i.to} to={i.to} end>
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
