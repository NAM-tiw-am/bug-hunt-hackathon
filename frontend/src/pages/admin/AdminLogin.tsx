import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Wordmark } from '../../components/chrome'
import { Panel, Button, Field, ErrorBanner, PortalHandoffNotice, isWrongPortal } from '../../ui/components'
import { useAuth } from '../../lib/auth'
import { staffHomePathFor } from '../../staff/paths'
import { ApiRequestError } from '../../lib/api'
import { ShieldIcon } from '../../ui/icons'

export default function AdminLogin() {
  const { login, user, status } = useAuth()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  // F-011 (AUTH_EMAIL_BRIEF.md section 5 item 5): optional organization slug;
  // staff ambiguous-email disambiguation uses the same backend LoginIn.tenant
  // mechanism as participant login. Blank submits exactly as before.
  const [organization, setOrganization] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiRequestError | null>(null)

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await login(email.trim(), password, organization)
      // REM-002 Wave 4: this is the STAFF artifact's only sign-in page, so it
      // admits every staff role: reviewers land on /review, organizers and
      // admins on /admin (staffHomePathFor - staff-only import graph, PR
      // final R3). Participants sign in on the public participant artifact
      // instead; since PR #71 review finding 4 the SERVER refuses a
      // participant credential here with 403 AUTH_WRONG_PORTAL (the
      // portal-handoff notice for it lands with the wrong-portal-notices
      // slice), so this client-side role check is a belt-only fallback.
      if (res.user.role !== 'admin' && res.user.role !== 'organizer' && res.user.role !== 'reviewer') {
        setError(new ApiRequestError({ code: 'AUTH_FORBIDDEN', serverMessage: 'This account does not have staff access.' }))
        return
      }
      navigate(staffHomePathFor(res.user.role), { replace: true })
    } catch (err) {
      setError(err instanceof ApiRequestError ? err : new ApiRequestError({ code: 'UNKNOWN', serverMessage: 'Sign in failed. Try again.' }))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="wrap page" style={{ display: 'grid', justifyContent: 'center', alignContent: 'start' }}>
      <div style={{ width: 'min(100%, 440px)', display: 'grid', gap: 16, paddingTop: '7vh' }}>
        <header style={{ display: 'grid', gap: 6 }}>
          <Wordmark to="/admin" />
          <span className="exhibit-num" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}><ShieldIcon size={13} /> STAFF ACCESS</span>
          <h1 className="display" style={{ fontSize: 'clamp(1.5rem, 4vw, 2rem)', margin: 0 }}>Staff sign in</h1>
          <p className="muted small">Shared staff login for organizers, administrators and reviewers; individual credentials. Staff routes are protected server-side. Wrong credentials return one generic message; account existence is never revealed.</p>
        </header>

        {/* PR #71 review finding 4 (mirror case): a valid PARTICIPANT
            credential at the staff console is a handoff: the server answers
            AUTH_WRONG_PORTAL with the participant portal URL and this notice
            points the user there. */}
        {isWrongPortal(error) ? (
          <PortalHandoffNotice error={error} />
        ) : (
          error && <ErrorBanner error={error} title="Sign in failed" />
        )}

        <Panel as="section" ariaLabel="Admin sign in form">
          <form onSubmit={onSubmit} className="stack" style={{ gap: 14 }}>
            <Field label="Staff email" htmlFor="admin-login-email" required>
              <input id="admin-login-email" className="input mono" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@sdc.vitbhopal.ac.in" />
            </Field>
            <Field label="Password" htmlFor="admin-login-password" required>
              <input id="admin-login-password" className="input mono" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <Field label="Organization" htmlFor="admin-login-organization" hint="Optional. Fill it in if your email is registered with more than one organization.">
              <input id="admin-login-organization" className="input mono" type="text" autoComplete="off" maxLength={80} value={organization} onChange={(e) => setOrganization(e.target.value)} placeholder="your-organization-slug" />
            </Field>
            <Button type="submit" variant="primary" disabled={busy || !email || !password}>{busy ? 'Signing in' : 'Sign in'}</Button>
          </form>
        </Panel>

        {/* AUD-001 (PR #67): the self-service reset path was removed (its API
            contract never existed); another authorized admin resets a locked-out
            staff account from the step-up-protected roster operation. */}
        <p className="muted small">Forgot your password? Another authorized administrator must reset it for you from the admin console; self-service reset is not available.</p>
        <p className="muted small">{status === 'authed' && user ? `Currently signed in as ${user.email}.` : 'Participant sign-in lives on the public site (REM-002: separate artifacts).'}</p>
      </div>
    </div>
  )
}
