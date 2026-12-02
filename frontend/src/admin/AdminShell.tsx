import { useState } from 'react'
import { Link, NavLink, useNavigate } from 'react-router-dom'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAuth } from '../lib/auth'
import { api } from '../lib/api'
import { Wordmark } from '../components/chrome'
import { Button, Chip } from '../ui/components'
import { ToastProvider } from './ui'
import { ClipboardCheckIcon, GridIcon, LogoutIcon, MenuIcon, ServerIcon, UsersIcon } from './icons'
import { SettingsIcon as GearIcon, ShieldIcon, TeamIcon } from '../ui/icons'
import './admin.css'

interface NavItem {
  to: string
  label: string
  end?: boolean
  icon: (props: { size?: number }) => ReactNode
}

const NAV: NavItem[] = [
  { to: '/admin', label: 'Overview', end: true, icon: GridIcon },
  { to: '/admin/participants', label: 'Participants & Teams', icon: UsersIcon },
  { to: '/admin/setup', label: 'Event Setup', icon: ClipboardCheckIcon },
  { to: '/admin/infrastructure', label: 'Infrastructure', icon: ServerIcon },
]

const OPERATIONS_NAV: NavItem[] = [
  { to: '/admin/operations', label: 'Live Operations', icon: ShieldIcon },
  { to: '/admin/challenges', label: 'Challenge Tools', icon: TeamIcon },
]

/** The first event in the caller's tenant: the default event the pages act on. */
function useAdminEvent() {
  return useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: { id: string; name: string; status: string }[] }>('/v1/admin/events'),
    staleTime: 30_000,
  })
}

function EventBadge() {
  const eventsQ = useAdminEvent()
  const event = eventsQ.data?.events[0]
  if (eventsQ.isLoading) return <Chip tone="muted" size="lg">loading</Chip>
  if (!event) return <Chip tone="muted" size="lg">no event</Chip>
  return (
    <Chip tone={event.status === 'live' ? 'signal' : 'info'} size="lg">
      {event.status}
    </Chip>
  )
}

function ShellInner({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const [navOpen, setNavOpen] = useState(false)

  async function signOut() {
    await logout()
    navigate('/login', { replace: true })
  }

  return (
    <div className={`admin-shell ${navOpen ? 'nav-open' : ''}`}>
      <aside className="admin-sidebar" aria-label="Admin navigation">
        <div className="admin-brand">
          <Wordmark to="/admin" />
        </div>
        <nav className="admin-nav" aria-label="Sections">
          <span className="admin-nav-section">Control</span>
          {NAV.map((item) => {
            const Icon = item.icon
            return (
              <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`} onClick={() => setNavOpen(false)}>
                <Icon size={17} />
                <span>{item.label}</span>
              </NavLink>
            )
          })}
          <span className="admin-nav-section">Platform</span>
          {OPERATIONS_NAV.map((item) => {
            const Icon = item.icon
            return (
              <NavLink key={item.to} to={item.to} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`} onClick={() => setNavOpen(false)}>
                <Icon size={17} />
                <span>{item.label}</span>
              </NavLink>
            )
          })}
        </nav>
        <div style={{ marginTop: 'auto', padding: '12px 8px 4px', borderTop: '1px solid var(--line)' }}>
          <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Signed in</span>
          <div className="small" style={{ wordBreak: 'break-word' }}>{user?.email ?? 'admin'}</div>
          <div className="muted small mono">{user?.role ?? 'admin'}</div>
          <Button size="sm" style={{ marginTop: 10 }} onClick={() => void signOut()}>
            <LogoutIcon size={14} /> Sign out
          </Button>
        </div>
      </aside>

      <div className="admin-main">
        <header className="admin-topbar">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
            <span className="sidebar-toggle"><Button size="sm" ariaLabel="Toggle navigation" onClick={() => setNavOpen((o) => !o)}><MenuIcon size={16} /></Button></span>
            <span className="overline-strong">Bug Hunt CTF {'·'} Admin</span>
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <EventBadge />
            <Link to="/admin/setup" className="btn btn-sm"><GearIcon size={14} /> Config</Link>
          </span>
        </header>
        <main className="admin-content" id="main">{children}</main>
      </div>
    </div>
  )
}

export function AdminShell({ children }: { children: ReactNode }) {
  return (
    <ToastProvider>
      <ShellInner>{children}</ShellInner>
    </ToastProvider>
  )
}
