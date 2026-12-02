import { useEffect, useLayoutEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { DEMO_MODE } from '../arena/config'
import { api } from '../lib/api'
import type { PublicEvent, TimeResponse } from '../lib/types'
import { clockOffset, fmtDateTime, proposedDateLabel } from '../lib/format'
import { CountdownTimer, ErrorBanner, LoadingLine, Panel, SectionHeading, StatusChip, useNowTick } from '../ui/components'
import { FlagIcon, ShieldIcon, TerminalCaretIcon } from '../ui/icons'

const EVENT_DATE_LINE = 'Proposed date: 6 December 2026, Asia/Kolkata (IST)'

function useScrollReveal(): void {
  useLayoutEffect(() => {
    if (typeof window === 'undefined' || !('IntersectionObserver' in window)) return

    // Opt elements into hiding only once the reveal machinery is confirmed
    // to run, and before first paint (useLayoutEffect). Without this class
    // the CSS keeps .scroll-reveal content visible, so users without JS or
    // without IntersectionObserver never lose access to the sections.
    document.documentElement.classList.add('js-reveal')

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            entry.target.classList.add('is-revealed')
            observer.unobserve(entry.target)
          }
        }
      },
      { threshold: 0.08, rootMargin: '0px 0px -30px 0px' }
    )

    const elements = document.querySelectorAll('.scroll-reveal')
    elements.forEach((el) => observer.observe(el))

    return () => observer.disconnect()
  }, [])
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(
    () => typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
  useEffect(() => {
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)')
    const onChange = () => setReduced(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  return reduced
}

function useServerOffset(): number | null {
  const q = useQuery({
    queryKey: ['public-time'],
    queryFn: () => api<TimeResponse>('/v1/time'),
    refetchInterval: 60_000,
  })
  if (q.data) return clockOffset(q.data.server_time)
  return null
}

/* ---------- decorative flag illustration ---------- */

function FlagIllustration() {
  const reducedMotion = usePrefersReducedMotion()
  return (
    <svg
      viewBox="0 0 220 220"
      width={280}
      height={280}
      fill="none"
      aria-hidden="true"
      style={{ maxWidth: '100%', height: 'auto' }}
    >
      {/* Dotted arc base */}
      <path
        d="M40 188 Q110 218 180 188"
        stroke="var(--line-strong)"
        strokeWidth="1.2"
        strokeDasharray="3.5 5"
        strokeLinecap="round"
      />
      {/* Pole */}
      <line
        x1="72" y1="30" x2="72" y2="198"
        stroke="var(--signal-dim)"
        strokeWidth="2.5"
        strokeLinecap="round"
      />
      {/* Pole cap */}
      <circle cx="72" cy="28" r="3.5" fill="var(--signal)" />

      {/* Flag body with continuous, fluid wave motion */}
      <path
        className="flag-cloth-path"
        d="M72 35 C102 30, 136 44, 172 38 Q165 62, 172 86 C136 92, 102 78, 72 83 Z"
        fill="var(--signal)"
      >
        {/* SMIL animations cannot be disabled by CSS media queries, so the
            cloth wave is rendered only when the user has not asked the OS
            for reduced motion. The static base path below remains. */}
        {!reducedMotion && (
          <animate
            attributeName="d"
            dur="2.4s"
            repeatCount="indefinite"
            values="
              M72 35 C102 30, 136 44, 172 38 Q165 62, 172 86 C136 92, 102 78, 72 83 Z;
              M72 35 C108 38, 142 32, 172 44 Q168 68, 172 92 C142 80, 108 86, 72 83 Z;
              M72 35 C102 42, 136 28, 172 36 Q164 60, 172 84 C136 76, 102 90, 72 83 Z;
              M72 35 C106 33, 140 43, 172 40 Q167 65, 172 88 C140 91, 106 81, 72 83 Z;
              M72 35 C102 30, 136 44, 172 38 Q165 62, 172 86 C136 92, 102 78, 72 83 Z
            "
            calcMode="spline"
            keySplines="0.4 0 0.2 1; 0.4 0 0.2 1; 0.4 0 0.2 1; 0.4 0 0.2 1"
            keyTimes="0; 0.25; 0.5; 0.75; 1"
          />
        )}
      </path>

      {/* Code symbol on flag (gently undulating in sync) */}
      <g className="flag-glyph-wave">
        <text
          x="117"
          y="69"
          fontFamily="'IBM Plex Mono', ui-monospace, monospace"
          fontSize="22"
          fill="var(--ink)"
          textAnchor="middle"
          fontWeight="600"
        >
          {'< / >'}
        </text>
      </g>

      {/* Trailing wisps fluttering in wind */}
      <path className="flag-wisp-1" d="M172 50 Q182 48 186 52" stroke="var(--signal)" strokeWidth="1.5" fill="none" strokeLinecap="round" />
      <path className="flag-wisp-2" d="M172 65 Q180 63 184 67" stroke="var(--signal)" strokeWidth="1.3" fill="none" strokeLinecap="round" />
      <path className="flag-wisp-3" d="M172 80 Q178 78 182 82" stroke="var(--signal)" strokeWidth="1.1" fill="none" strokeLinecap="round" />

      {/* Decorative crosses and dots floating subtly */}
      <g className="flag-sparkle">
        <text x="190" y="38" fontFamily="'IBM Plex Mono', monospace" fontSize="15" fill="var(--line-strong)">+</text>
        <text x="198" y="78" fontFamily="'IBM Plex Mono', monospace" fontSize="11" fill="var(--line-strong)">+</text>
        <text x="190" y="108" fontFamily="'IBM Plex Mono', monospace" fontSize="14" fill="var(--line-strong)">+</text>
        <circle cx="52" cy="100" r="1.8" fill="var(--line-strong)" />
        <circle cx="202" cy="95" r="1.5" fill="var(--line-strong)" />
      </g>
    </svg>
  )
}

/* ---------- live event clock ---------- */

function EventStatusStrip() {
  const timeQ = useQuery({
    queryKey: ['public-time'],
    queryFn: () => api<TimeResponse>('/v1/time'),
    refetchInterval: 60_000,
  })
  const eventQ = useQuery({
    queryKey: ['public-event'],
    queryFn: () => api<{ event: PublicEvent | null }>('/v1/public/event'),
    refetchInterval: 60_000,
  })
  const nowMs = useNowTick()
  const offset = timeQ.data ? clockOffset(timeQ.data.server_time) : null
  const event = eventQ.data?.event ?? null

  // Short date label for the countdown header, e.g. "6 Dec"
  const countdownDateLabel = event?.starts_at
    ? new Date(event.starts_at).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' })
    : null

  return (
    <section className="panel landing-reveal landing-d5" aria-label="Live event status">
      <div className="landing-clock-header">
        {!eventQ.isError && <span className="landing-clock-live">Live</span>}
        <span className="landing-clock-label">Event clock</span>
      </div>
      <div className="landing-clock-body">
        <div className="landing-clock-info">
          {eventQ.isLoading && <LoadingLine label="Loading event record" />}
          {eventQ.isError && <ErrorBanner error={eventQ.error} onRetry={() => void eventQ.refetch()} />}
          {eventQ.data?.event === null && (
            <>
              <div className="landing-clock-event-row">
                <StatusChip value="pending" />
                <span className="mono small">Proposed date: {proposedDateLabel()}</span>
              </div>
              <p className="muted small" style={{ margin: 0 }}>
                Event details pending publication. The organizers publish the final schedule, rules version and
                assignments here once the event record goes live.
              </p>
            </>
          )}
          {event && (
            <>
              <div className="landing-clock-event-row">
                <span className="landing-clock-event-name">{event.name}</span>
                <StatusChip value={event.status} size="lg" />
              </div>
              <div className="muted small mono">
                {event.starts_at
                  ? `Starts ${fmtDateTime(event.starts_at)}`
                  : 'Start time not announced'}{' '}
                · {event.duration_minutes} min · {event.max_teams} teams max
              </div>
            </>
          )}
        </div>
        <div className="landing-countdown-block">
          {event?.starts_at && !timeQ.isError && (
            <CountdownTimer
              targetMs={new Date(event.starts_at).getTime()}
              nowMs={nowMs + (offset ?? 0)}
              label={countdownDateLabel ? `Starts in · ${countdownDateLabel}` : 'Starts in'}
            />
          )}
          {(!eventQ.data || !event?.starts_at) && (
            <div style={{ display: 'grid', gap: 4 }}>
              <span className="overline">Server clock</span>
              <span className="countdown" style={{ fontSize: 18 }}>
                {timeQ.data ? fmtDateTime(new Date(timeQ.data.server_time).toISOString()) : '--'}
              </span>
            </div>
          )}
          <div className="muted small mono" style={{ marginTop: 6 }}>
            Time source: platform server, rendered in IST
          </div>
        </div>
      </div>
    </section>
  )
}

/* ---------- section: event overview ---------- */

function EventOverview() {
  return (
    <section id="how-it-works" className="scroll-reveal" aria-labelledby="overview-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="01" title="Event overview" note="SDC · full-stack debugging" />
      <div className="grid-2">
        <div>
          <p className="serif-quote">
            One full-stack application. Ten planted defects across backend routes, database access and front-end
            logic. One hundred and eighty minutes to trace every failure to its root cause, repair the code, and
            file evidence that convinces the reviewers.
          </p>
          <p>
            Fall Back is an offline debugging competition. Every team works on the same seeded codebase at its own
            machine. Reports are structured: a file, a line range, a category, and an explanation of the root cause.
            A set of optional CTF flags hidden in the challenge pays capped bonus points.
          </p>
        </div>
        <dl className="dsheet panel" style={{ padding: '4px 16px' }}>
          <dt>Mode</dt>
          <dd>Offline, on campus, own laptop</dd>
          <dt>Date</dt>
          <dd>{EVENT_DATE_LINE}</dd>
          <dt>Duration</dt>
          <dd>180 minutes, server-timed</dd>
          <dt>Team size</dt>
          <dd>4 to 5 participants</dd>
          <dt>Domain</dt>
          <dd>Full-stack debugging (Node.js, SQLite, browser front end)</dd>
          <dt>Scoring</dt>
          <dd>Functional tests, code review, evidence quality</dd>
          <dt>Bonus</dt>
          <dd>Optional CTF flags, capped</dd>
          <dt>Organizer</dt>
          <dd>Software Development Club, VIT Bhopal University</dd>
        </dl>
      </div>
    </section>
  )
}

/* ---------- section: format ---------- */

const FORMAT_PARTS = [
  { num: 'P1', title: 'Setup and bug reconnaissance', minutes: 30, note: 'Run the app, map the codebase, log first symptoms.' },
  { num: 'P2', title: 'Debugging and root-cause analysis', minutes: 35, note: 'Reproduce failures, trace causes, file structured reports.' },
  { num: 'P3', title: 'Full-stack repair and CTF side quests', minutes: 60, note: 'Fix the defects end to end; chase the optional flags.' },
  { num: 'P4', title: 'Testing, verification and demonstration', minutes: 25, note: 'Verify fixes against the expected behavior and demonstrate.' },
]

function TheFormat() {
  return (
    <section className="scroll-reveal" aria-labelledby="format-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="02" title="The format" note="180 working minutes" />
      <div className="timeline">
        {FORMAT_PARTS.map((p, i) => (
          <div className="timeline-item" key={p.num}>
            <div className="timeline-num">{p.num}</div>
            <div style={{ display: 'flex', gap: 12, justifyContent: 'space-between', flexWrap: 'wrap', alignItems: 'baseline' }}>
              <div>
                <div className="timeline-title">{p.title}</div>
                <div className="muted small" style={{ marginTop: 4 }}>{p.note}</div>
              </div>
              <span className="chip chip-tone-signal">{p.minutes} MIN</span>
            </div>
            {i === FORMAT_PARTS.length - 1 && (
              <div className="overline" style={{ gridColumn: '2', paddingTop: 6 }}>
                Plus registration, briefing and final evaluation windows managed by the organizers
              </div>
            )}
          </div>
        ))}
      </div>
    </section>
  )
}

/* ---------- section: scoring ---------- */

const SCORE_SEGMENTS = [
  { label: 'Functional tests', pct: 50, bg: 'var(--signal)' },
  { label: 'Code review', pct: 30, bg: 'var(--info)', fg: 'var(--ink)' },
  { label: 'Evidence and report quality', pct: 20, bg: 'var(--ok)' },
]

function Scoring() {
  return (
    <section className="scroll-reveal" aria-labelledby="scoring-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="03" title="Scoring" note="provisional, frozen before the event" />
      <div className="scorebar" role="img" aria-label="Score split: functional tests 50 percent, code review 30 percent, evidence and report quality 20 percent">
        {SCORE_SEGMENTS.map((s) => (
          <div
            key={s.label}
            className="scorebar-seg"
            style={{ width: `${s.pct}%`, background: s.bg, color: s.fg ?? 'var(--ink)' }}
          >
            {s.pct}%
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
        {SCORE_SEGMENTS.map((s) => (
          <span key={s.label} className="chip" style={{ borderColor: s.bg, color: 'var(--paper)' }}>
            <span aria-hidden="true" style={{ width: 8, height: 8, background: s.bg, display: 'inline-block' }} />
            {s.label} {s.pct}%
          </span>
        ))}
      </div>
      <p className="muted small">
        Verified CTF flags add bonus points on top of the main score, capped at 100 points per team. Claimed
        severity is informational; awarded points come from the hidden ground truth. Definitively invalid reports
        may carry a small capped penalty, applied only at finalization. Tie-break order: total score, then fewer
        invalid reports, then the earlier last accepted finding.
      </p>
    </section>
  )
}

/* ---------- section: side quests ---------- */

const SIDE_ITEMS = [
  {
    n: '1',
    title: 'Flags live inside the challenge app',
    body: 'Hidden strings and endpoints sit in the seeded codebase: broken access control paths, encoded comments, artifacts the app should never have shipped. Investigating them is in scope.',
  },
  {
    n: '2',
    title: 'Submit the exact code',
    body: 'Capture the flag string and submit it through the platform. Each verified flag pays bonus points; duplicate or wrong codes return nothing.',
  },
  {
    n: '3',
    title: 'Bonus, never a substitute',
    body: 'The total CTF bonus is capped (100 points, provisional). Flags pad a strong debugging score; they do not replace bug reports or repairs.',
  },
]

function SideQuests() {
  return (
    <section className="scroll-reveal" aria-labelledby="sidequests-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="04" title="Side quests" note="optional CTF track" />
      <div className="grid-split">
        <p>
          The challenge app ships with a short CTF layer. Solving it is optional: main scoring stays on the bug
          reports and repairs, while verified flags pay capped bonus points. Flags reward the same instincts the
          main task does, reading code carefully and questioning what a route really does.
        </p>
        <div className="ruled panel">
          {SIDE_ITEMS.map((item) => (
            <div key={item.n} style={{ padding: '14px 16px', display: 'flex', gap: 14 }}>
              <span className="timeline-num" style={{ fontSize: 16 }}>{item.n}</span>
              <div>
                <div style={{ fontWeight: 600 }}>{item.title}</div>
                <div className="muted small" style={{ marginTop: 4 }}>{item.body}</div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

/* ---------- section: conduct ---------- */

const CONDUCT_POINTS = [
  'Attack only the provided challenge application, on your own machine, inside the event window.',
  'The platform, venue network, other teams and any external system are out of bounds. Attacking them is grounds for disqualification.',
  'Verdicts on reports stay hidden until results are released. Probing the evaluation with template reports is a violation.',
  'Do not share findings, code or flags between teams. Screenshots of the challenge and external AI tools are prohibited for the main task.',
  'After release, teams may dispute results through the platform within the announced window. Resolutions are final.',
]

function Conduct() {
  return (
    <section className="scroll-reveal" aria-labelledby="conduct-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="05" title="Conduct" note="scope and fair play" />
      <div className="grid-2">
        <div className="ruled panel">
          {CONDUCT_POINTS.map((p) => (
            <p key={p.slice(0, 24)} style={{ padding: '12px 16px', margin: 0 }}>
              {p}
            </p>
          ))}
        </div>
        <div className="stack">
          <div className="banner banner-tone-signal">
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <ShieldIcon size={15} />
              <span className="banner-title">Platform safe harbor</span>
            </div>
            <div className="small">
              Found a weakness in the competition platform itself? Report it privately to the organizers
              immediately. Good-faith reports are welcomed and will not be penalized.
            </div>
          </div>
          <div className="banner banner-tone-info">
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <FlagIcon size={15} />
              <span className="banner-title">Accounts are personal</span>
            </div>
            <div className="small">
              One account per person, created by organizers through the admin panel.
              Account sharing is prohibited.
            </div>
          </div>
          <div>
            <Link to="/rules" className="btn btn-ghost" style={{ width: '100%' }}>
              Read the full rules
            </Link>
          </div>
        </div>
      </div>
    </section>
  )
}

/* ---------- section: faq ---------- */

const FAQ: { q: string; a: string }[] = [
  {
    q: 'Who can participate and how do we register?',
    a: 'Teams of 4 to 5 participants, registered by the Software Development Club, VIT Bhopal University. Organizers create accounts through the admin panel; members then sign in with their email id. Accounts are personal and sharing them is prohibited.',
  },
  {
    q: 'What exactly do we receive at the start?',
    a: 'Every team gets the same preconfigured full-stack application with intentionally planted defects, plus repository access through the platform. You inspect it, reproduce failures, fix them and submit structured bug reports before the deadline.',
  },
  {
    q: 'What does a valid bug report need?',
    a: 'A target file, a line range of at most 25 lines, a category from the taxonomy, a title, and an explanation of the root cause. Evidence is required for borderline matches. The server enforces per-file and per-round report caps.',
  },
  {
    q: 'Does claiming high severity earn more points?',
    a: 'No. Claimed severity is informational. Points come from the hidden ground truth: functional tests, reviewer judgment on the fix, and evidence quality.',
  },
  {
    q: 'When do we see feedback and results?',
    a: 'Feedback on individual reports stays hidden until the organizers release results. The leaderboard visibility follows the stage configuration: hidden, delayed snapshots, or public.',
  },
  {
    q: 'What if we find a vulnerability in the platform itself?',
    a: 'Report it privately to the organizers immediately. Good-faith platform security reports are welcomed under the safe harbor and will not be penalized.',
  },
]

function Faq() {
  return (
    <section className="scroll-reveal" aria-labelledby="faq-h" style={{ display: 'grid', gap: 12 }}>
      <SectionHeading num="06" title="Questions" note="from the rules" />
      <div>
        {FAQ.map((item) => (
          <div className="faq-item" key={item.q}>
            <h3 className="faq-q">{item.q}</h3>
            <p className="muted small" style={{ maxWidth: '72ch' }}>{item.a}</p>
          </div>
        ))}
      </div>
    </section>
  )
}

/* ---------- landing page ---------- */

export default function Landing() {
  useServerOffset()
  useScrollReveal()

  return (
    <div className="wrap page stack-lg">
      {/* Hero */}
      <section className="landing-hero" aria-labelledby="hero-h">
        <div>
          <div className="landing-meta landing-reveal landing-d1">
            <span>SDC, VIT Bhopal</span>
            <span className="landing-meta-sep">·</span>
            <span>6 December 2026</span>
            <span className="landing-meta-sep">·</span>
            <span>Offline</span>
            <span className="landing-meta-sep">·</span>
            <span>Teams of 4 to 5</span>
          </div>
          <h1 className="landing-title landing-reveal landing-d2" id="hero-h">
            TheFallBack
          </h1>
          <p className="landing-subtitle landing-reveal landing-d3">
            A broken full-stack app. Your team. A working build.
          </p>
          <p className="landing-desc landing-reveal landing-d3">
            Inspect the codebase, diagnose frontend and backend failures, restore
            expected functionality, and capture optional CTF flags for bonus points.
          </p>
          <div className="landing-ctas landing-reveal landing-d4">
            <Link to="/login" className="btn btn-primary">
              Enter Competition
            </Link>
            <a href="#how-it-works" className="btn btn-ghost">
              How it works
            </a>
            <Link to="/rules" className="landing-text-link">
              Competition rules →
            </Link>
            {DEMO_MODE && (
              <Link to="/arena/overview" className="btn btn-ghost">
                Open demo workspace
              </Link>
            )}
          </div>
          {DEMO_MODE && (
            <p className="muted small mono" style={{ marginTop: 10 }}>
              Demo workspace uses sample data. No account is required.
            </p>
          )}
        </div>
        <div className="landing-hero-illustration landing-reveal landing-d4">
          <FlagIllustration />
        </div>
      </section>

      <EventStatusStrip />

      <EventOverview />
      <TheFormat />
      <Scoring />
      <SideQuests />
      <Conduct />
      <Faq />

      {/* Final call line */}
      <div className="scroll-reveal">
        <Panel exhibit="EX-END" title="How to enter" className="panel">
          <div className="grid-split">
            <div>
              <p className="serif-quote">
                Registrations run through the club. Organizers create accounts through the admin panel; members then
                sign in with their email id. Accept the rules and you are in. On event day, sign in and the lobby takes
                over: round state, announcements and your assignment.
              </p>
              <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 14 }}>
                <Link to="/login" className="btn btn-primary">Enter Competition Lobby</Link>
                <Link to="/rules" className="btn btn-ghost">Read Full Rules</Link>
              </div>
            </div>
            <div className="ruled panel-2" style={{ padding: '6px 16px' }}>
              <div className="kv-row">
                <span className="kv-key">Round flow</span>
                <span className="stage-flow">draft {'>'} sealed {'>'} armed {'>'} active {'>'} ended {'>'} evaluating {'>'} released</span>
              </div>
              <div className="kv-row">
                <span className="kv-key">Surface</span>
                <span className="stage-flow">editor {'+'} report desk {'+'} receipts</span>
              </div>
              <div className="kv-row" style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                <span className="kv-key">Bring</span>
                <span className="stage-flow" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <TerminalCaretIcon size={13} /> your laptop, charger, student ID
                </span>
              </div>
            </div>
          </div>
        </Panel>
      </div>
    </div>
  )
}
