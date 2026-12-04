import { useState } from 'react'
import { Link, NavLink, useNavigate } from 'react-router-dom'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAuth } from '../lib/auth'
import { api } from '../lib/api'
import type { AdminEvent, IncidentsResponse } from '../lib/types'
import { Wordmark } from '../components/chrome'
import { Button, Chip } from '../ui/components'
import { AdminProvider } from './store'
import { ToastProvider } from './ui'
import { BellIcon, ClipboardCheckIcon, GridIcon, IncidentIcon, KeyIcon, LogoutIcon, MenuIcon, ServerIcon, SlidersIcon, TrophyIcon, UsersIcon } from './icons'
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
  { to: '/admin/participants', label: 'Participants', icon: UsersIcon },
  { to: '/admin/evaluations', label: 'Evaluations', icon: ClipboardCheckIcon },
  { to: '/admin/scoreboard', label: 'Scoreboard', icon: TrophyIcon },
  { to: '/admin/malpractice', label: 'Malpractice & Activity', icon: IncidentIcon },
  { to: '/admin/infrastructure', label: 'Infrastructure', icon: ServerIcon },
  { to: '/admin/event-config', label: 'Event Configuration', icon: SlidersIcon },
  { to: '/admin/admins', label: 'Admin Accounts', icon: KeyIcon },
]

const OPERATIONS_NAV: NavItem[] = [
  { to: '/admin/operations', label: 'Live Operations', icon: ShieldIcon },
  { to: '/admin/challenges', label: 'Challenge Tools', icon: TeamIcon },
  { to: '/admin/notifications', label: 'Notification Centre', icon: BellIcon },
]

// Review fix (wave 4, cycle 1): the shell chrome (event status, incident
// badge) reads the REAL API instead of the demo store, so sample data no
// longer surrounds the now-real operations pages. Real event statuses come
// from the events state machine (draft/configured/ready/live/closed/finalized).
const REAL_EVENT_TONE: Record<string, 'ok' | 'signal' | 'muted' | 'info'> = {
  live: 'signal',
  closed: 'muted',
  finalized: 'muted',
  draft: 'info',
  configured: 'info',
  ready: 'info',
}

function ShellInner({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const [navOpen, setNavOpen] = useState(false)
  // Real event + incident state for the shell chrome (see REAL_EVENT_TONE note).
  // Review fix (round 3, m8): reuse the shared 'admin-events' cache key (a
  // private 'admin-shell-events' key duplicated the same fetch) and prefer
  // the LIVE event for the chrome - the list is created_at DESC, so events[0]
  // is just the NEWEST event; with more than one event the chip and the
  // malpractice badge could reflect a stale draft instead of the live one.
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: AdminEvent[] }>('/v1/admin/events'),
    refetchInterval: 30_000,
  })
  const events = eventsQ.data?.events ?? []
  const currentEvent = events.find((e) => e.status === 'live') ?? events[0]
  const incidentsQ = useQuery({
    queryKey: ['admin-shell-incidents', currentEvent?.id],
    queryFn: () => api<IncidentsResponse>(`/v1/admin/events/${currentEvent!.id}/incidents?limit=100`),
    refetchInterval: 30_000,
    enabled: Boolean(currentEvent?.id),
  })
  const eventTone = REAL_EVENT_TONE[currentEvent?.status ?? ''] ?? 'muted'
  const openIncidents = (incidentsQ.data?.incidents ?? []).filter(
    (i) => i.status === 'new' || i.status === 'under_review',
  ).length

  async function signOut() {
    await logout()
    navigate('/login', { replace: true })
  }

  return (
    <div className={`admin-shell ${navOpen ? 'nav-open' : ''}`}>
      <aside className="admin-sidebar" id="admin-sidebar" aria-label="Admin navigation">
        <div className="admin-brand">
          <Wordmark to="/admin" />
        </div>
        <div style={{ padding: '4px 8px 8px' }}>
          <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Event</span>
          <span className={`chip chip-tone-${eventTone}`} title="Overall event status (live API)">
            {currentEvent?.status ?? (eventsQ.isError ? 'status unavailable' : eventsQ.isSuccess ? 'no event' : '...')}
          </span>
          <div className="muted small" style={{ marginTop: 6 }}>{currentEvent?.name ?? (eventsQ.isError ? 'event unavailable' : eventsQ.isSuccess ? 'no event' : 'loading event')} {'·'} SDC</div>
        </div>
        <nav className="admin-nav" aria-label="Sections">
          <span className="admin-nav-section">Control</span>
          {NAV.map((item) => {
            const Icon = item.icon
            return (
              <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`} onClick={() => setNavOpen(false)}>
                <Icon size={17} />
                <span>{item.label}</span>
                {item.to === '/admin/malpractice' && openIncidents > 0 && <span className="badge-count">{openIncidents}</span>}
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
            {/* PDF-NIT-18: the toggle carries its expanded state and the
                region it controls (a raw button because the shared Button
                does not take aria-expanded). */}
            <span className="sidebar-toggle"><button type="button" className="btn btn-sm" aria-label="Toggle navigation" aria-expanded={navOpen} aria-controls="admin-sidebar" onClick={() => setNavOpen((o) => !o)}><MenuIcon size={16} /></button></span>
            <span className="overline-strong">Bug Hunt CTF {'·'} Admin</span>
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <Chip tone={eventTone} size="lg">{currentEvent?.status ?? (eventsQ.isError ? 'status unavailable' : eventsQ.isSuccess ? 'no event' : '...')}</Chip>
            <Link to="/admin/event-config" className="btn btn-sm"><GearIcon size={14} /> Config</Link>
          </span>
        </header>
        <main className="admin-content" id="main">{children}</main>
      </div>
    </div>
  )
}

export function AdminShell({ children }: { children: ReactNode }) {
  return (
    <AdminProvider>
      <ToastProvider>
        <ShellInner>{children}</ShellInner>
      </ToastProvider>
    </AdminProvider>
  )
}
