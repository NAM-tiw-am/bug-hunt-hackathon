import { useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAuth, homePathFor } from '../lib/auth'
import { ApiRequestError } from '../lib/api'
import { Button, ErrorBanner, Field, Panel, PortalHandoffNotice, isWrongPortal } from '../ui/components'

export default function Login() {
  const { login, user, status } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  // F-011 (AUTH_EMAIL_BRIEF.md §5 item 5): optional organization slug. The
  // auth provider omits the key when it is blank, so an empty value submits
  // exactly as before.
  const [organization, setOrganization] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiRequestError | null>(null)

  // Already signed in (or signed in during this render): go to the role home.
  useEffect(() => {
    if (status === 'authed' && user) {
      const from = (location.state as { from?: string } | null)?.from
      navigate(from ?? homePathFor(user.role), { replace: true })
    }
  }, [status, user, navigate, location.state])

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await login(email.trim(), password, organization)
      const from = (location.state as { from?: string } | null)?.from
      navigate(from ?? homePathFor(res.user.role), { replace: true })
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
          <span className="exhibit-num">EX-AUTH</span>
          <h1 className="display" style={{ fontSize: 'clamp(1.6rem, 4vw, 2.2rem)', margin: 0 }}>Sign in</h1>
          <p className="muted small">
            Sign in with your registered email. Only administrators can create accounts.
            Participants choose a password at first sign-in; no activation link is used.
          </p>
        </header>

        {/* PR #71 review finding 4: a valid STAFF credential on the public
            portal is a handoff, not a failure: the server answers
            AUTH_WRONG_PORTAL with the staff portal URL and this notice
            navigates the user there instead of dumping them on the landing
            page. Everything else keeps the generic error banner. */}
        {isWrongPortal(error) ? (
          <PortalHandoffNotice error={error} />
        ) : (
          error && <ErrorBanner error={error} title="Sign in failed" />
        )}

        <Panel as="section" ariaLabel="Sign in form">
          <form onSubmit={onSubmit} className="stack" style={{ gap: 14 }}>
            <Field label="Email" htmlFor="login-email" required>
              <input
                id="login-email"
                className="input mono"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@vitbhopal.ac.in"
              />
            </Field>
            <Field label="Password" htmlFor="login-password" required>
              <input
                id="login-password"
                className="input mono"
                type="password"
                autoComplete="current-password"
                minLength={12}
                maxLength={200}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Your account password"
              />
            </Field>
            <Field label="Organization" htmlFor="login-organization" hint="Optional. Fill it in if your email is registered with more than one organization.">
              <input
                id="login-organization"
                className="input mono"
                type="text"
                autoComplete="off"
                maxLength={80}
                value={organization}
                onChange={(e) => setOrganization(e.target.value)}
                // Review round 2 (L4): never echo a REAL tenant slug into the
                // page source every visitor downloads - a generic example
                // keeps the field self-explanatory without publishing the
                // seeded tenant's identifier.
                placeholder="your-organization-slug"
              />
            </Field>
            <Button type="submit" variant="primary" disabled={busy || !email || !password}>
              {busy ? 'Signing in' : 'Sign in'}
            </Button>
          </form>
        </Panel>

        <p className="muted small">
          Not registered? Contact an administrator. The server rejects unregistered emails and
          incorrect passwords with the same generic response.
        </p>
      </div>
    </div>
  )
}
