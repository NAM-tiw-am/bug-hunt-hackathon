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

/* Banner shapes for the cloth sway: the base shape plus the in-between
   keyframes, shared by the carbon fill and the weave overlay so both paths
   morph in lockstep. Only the fabric moves; the mast, collar, pedestal and
   ground line are static. */
const CLOTH_PATHS = [
  'M131 48 C165 46, 200 56, 228 62 L228 104 C200 116, 165 124, 131 118 Z',
  'M131 48 C168 49, 202 61, 226 68 L226 108 C200 119, 162 121, 131 118 Z',
  'M131 48 C163 44, 197 54, 229 60 L229 102 C199 114, 162 122, 131 118 Z',
  'M131 48 C166 47, 199 53, 227 64 L227 106 C201 117, 163 123, 131 118 Z',
  'M131 48 C165 46, 200 56, 228 62 L228 104 C200 116, 165 124, 131 118 Z',
]

const CLOTH_SWAY_VALUES = `${CLOTH_PATHS.join('; ')}`

function FlagIllustration() {
  const reducedMotion = usePrefersReducedMotion()
  return (
    <svg
      viewBox="0 0 260 320"
      width={280}
      height={344}
      fill="none"
      aria-hidden="true"
      style={{ maxWidth: '100%', height: 'auto' }}
    >
      <defs>
        {/* Carbon weave: offset horizontal and vertical strands */}
        <pattern id="carbonWeave" width="8" height="8" patternUnits="userSpaceOnUse">
          <path d="M0 2h4M4 6h4" stroke="#3f474f" strokeWidth="1" opacity="0.5" />
          <path d="M2 0v4M6 4v4" stroke="#3f474f" strokeWidth="1" opacity="0.32" />
        </pattern>
      </defs>

      {/* Ground line */}
      <line x1="84" y1="292.5" x2="176" y2="292.5" stroke="var(--line-strong)" strokeWidth="1.2" />

      {/* Weighted pedestal: base plate, tapered riser, collar */}
      <rect x="96" y="282" width="68" height="10" fill="#1d2126" stroke="#3a4046" strokeWidth="1" />
      <polygon points="120,262 140,262 146,282 114,282" fill="#1a1e23" stroke="#3a4046" strokeWidth="1" />
      <rect x="122" y="254" width="16" height="9" fill="#23282e" stroke="#3a4046" strokeWidth="1" />
      {/* Status strip on the base */}
      <rect x="122" y="285.5" width="16" height="2" fill="var(--signal)" />

      {/* Mast: tone-stepped steel with a bright specular core */}
      <rect x="127.5" y="28" width="5" height="226" fill="#454d55" />
      <rect x="128.3" y="28" width="3.4" height="226" fill="#8f99a1" />
      <rect x="129.5" y="28" width="1.2" height="226" fill="#e8edf1" />

      {/* Mast finial */}
      <circle cx="130" cy="25" r="3.5" fill="var(--signal)" />

      {/* Tapered carbon-weave banner with continuous, fluid cloth sway.
          SMIL animations cannot be disabled by CSS media queries, so the
          cloth wave renders only when the user has not asked the OS for
          reduced motion. The static base shape remains. */}
      <path d={CLOTH_PATHS[0]} fill="#1c2126" stroke="#3a4046" strokeWidth="1">
        {!reducedMotion && (
          <animate
            attributeName="d"
            dur="2.4s"
            repeatCount="indefinite"
            values={CLOTH_SWAY_VALUES}
            calcMode="spline"
            keySplines="0.4 0 0.2 1; 0.4 0 0.2 1; 0.4 0 0.2 1; 0.4 0 0.2 1"
            keyTimes="0; 0.25; 0.5; 0.75; 1"
          />
        )}
      </path>
      {/* Weave overlay: same shape, same sway, rendered as a strand grid */}
      <path d={CLOTH_PATHS[0]} fill="url(#carbonWeave)">
        {!reducedMotion && (
          <animate
            attributeName="d"
            dur="2.4s"
            repeatCount="indefinite"
            values={CLOTH_SWAY_VALUES}
            calcMode="spline"
            keySplines="0.4 0 0.2 1; 0.4 0 0.2 1; 0.4 0 0.2 1; 0.4 0 0.2 1"
            keyTimes="0; 0.25; 0.5; 0.75; 1"
          />
        )}
      </path>

      {/* Code symbol on the banner (gently undulating in sync) */}
      <g className="flag-glyph-wave">
        <text
          x="180"
          y="91"
          fontFamily="'IBM Plex Mono', ui-monospace, monospace"
          fontSize="24"
          fill="var(--signal)"
          textAnchor="middle"
          fontWeight="600"
        >
          {'</>'}
        </text>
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
            One full-stack application. Twenty-two planted award units. Four levels. One hundred
            and eighty server-timed minutes to find every defect, repair the code and prove it.
          </p>
          <p>
            Fall Back is an offline debugging competition. Every team gets the same seeded codebase
            on its own machine. Levels 1 and 2 are read-only bug hunts: flags name a file, a line
            range, a category and a root cause. Levels 3 and 4 open the editable workspace for
            repairs, regression tests and documentation.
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

/* ---------- section: the four levels ---------- */

const LEVEL_PARTS = [
  { num: 'L1', title: 'Find the Bugs', note: 'Read-only hunt. Flags point at one file and line. 12 guided award units.' },
  { num: 'L2', title: 'Trace the Cross-File Defect', note: 'Read-only hunt across files. Flags cover several ordered locations. 10 award units.' },
  { num: 'L3', title: 'Repair and Side Quest', note: 'Editable workspace. Fix the defects end to end and chase the optional CTF flags.' },
  { num: 'L4', title: 'Tests and Documentation', note: 'Add a regression test for each repaired ticket and document the work.' },
]

function TheFormat() {
  return (
    <section className="scroll-reveal" aria-labelledby="format-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="02" title="The four levels" note="180 server-timed minutes" />
      <div className="timeline">
        {LEVEL_PARTS.map((p, i) => (
          <div className="timeline-item" key={p.num}>
            <div className="timeline-num">{p.num}</div>
            <div style={{ display: 'flex', gap: 12, justifyContent: 'space-between', flexWrap: 'wrap', alignItems: 'baseline' }}>
              <div>
                <div className="timeline-title">{p.title}</div>
                <div className="muted small" style={{ marginTop: 4 }}>{p.note}</div>
              </div>
              <span className="chip chip-tone-signal">LEVEL {i + 1}</span>
            </div>
            {i === LEVEL_PARTS.length - 1 && (
              <div className="overline" style={{ gridColumn: '2', paddingTop: 6 }}>
                Registration, briefing and final evaluation windows are managed by the organizers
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
  { label: 'Functional tests', pct: 50, tone: 'volt', dot: 'score-legend-dot--volt' },
  { label: 'Code review', pct: 30, tone: 'mid', dot: 'score-legend-dot--mid' },
  { label: 'Evidence and report quality', pct: 20, tone: 'low', dot: 'score-legend-dot--low' },
]

function Scoring() {
  return (
    <section className="scroll-reveal" aria-labelledby="scoring-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="03" title="Scoring" note="provisional, frozen before the event" />
      <div className="scorebar" role="img" aria-label="Score split: functional tests 50 percent, code review 30 percent, evidence and report quality 20 percent">
        {SCORE_SEGMENTS.map((s) => (
          <div
            key={s.label}
            className={`scorebar-seg scorebar-seg--${s.tone}`}
            style={{ width: `${s.pct}%` }}
          >
            {s.pct}%
          </div>
        ))}
      </div>
      <div className="score-legend">
        {SCORE_SEGMENTS.map((s) => (
          <span key={s.label} className="chip">
            <span aria-hidden="true" className={`score-legend-dot ${s.dot}`} />
            {s.label} {s.pct}%
          </span>
        ))}
      </div>
      <p className="muted small">
        Verified CTF flags pay capped bonus points (100 max). Claimed severity is informational:
        points come from the hidden ground truth. Invalid reports carry a small capped penalty at
        finalization. Tie-breaks: total score, then fewer invalid reports, then the earlier last
        accepted finding.
      </p>
    </section>
  )
}

/* ---------- section: side quests ---------- */

const SIDE_ITEMS = [
  {
    n: '1',
    title: 'Flags live inside the challenge app',
    body: 'Hidden strings and endpoints sit in the seeded codebase: broken access paths, encoded comments, artifacts that should never have shipped.',
  },
  {
    n: '2',
    title: 'Submit the exact code',
    body: 'Capture the flag string and submit it through the platform. Verified flags pay bonus points; duplicates and wrong codes return nothing.',
  },
  {
    n: '3',
    title: 'Bonus, never a substitute',
    body: 'The CTF bonus is capped (100 points, provisional). Flags pad a strong debugging score; they never replace reports or repairs.',
  },
]

function SideQuests() {
  return (
    <section className="scroll-reveal" aria-labelledby="sidequests-h" style={{ display: 'grid', gap: 18 }}>
      <SectionHeading num="04" title="Side quests" note="optional CTF track" />
      <div className="grid-split">
        <p>
          The challenge app ships with a short CTF layer. Solving it is optional: the main score
          stays on bug reports and repairs, while verified flags pay capped bonus points. Flags
          reward the same instincts the main task does: reading code carefully and questioning
          what a route really does.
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
  'The platform, venue network, other teams and any external system are out of bounds. Attacking them means disqualification.',
  'Verdicts stay hidden until results are released. Probing the evaluation with template reports is a violation.',
  'Do not share findings, code or flags between teams. Screenshots of the challenge and external AI tools are prohibited for the main task.',
  'After release, disputes run through the platform within the announced window. Resolutions are final.',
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
    a: 'Teams of 4 to 5 participants, registered through the Software Development Club, VIT Bhopal University. Organizers create your account; you sign in with your email id. Accounts are personal.',
  },
  {
    q: 'What exactly do we receive at the start?',
    a: 'Every team gets the same preconfigured full-stack application with planted defects, plus repository access through the platform. You inspect it, reproduce failures, fix them and submit before the deadline.',
  },
  {
    q: 'What does a valid flag submission need?',
    a: 'A target file, a line range of at most 25 lines, a category, a title, and an explanation of the root cause. Evidence is required for borderline matches. The server enforces per-file and per-level caps.',
  },
  {
    q: 'Does claiming high severity earn more points?',
    a: 'No. Claimed severity is informational. Points come from the hidden ground truth: functional tests, reviewer judgment on the fix, and evidence quality.',
  },
  {
    q: 'When do we see feedback and results?',
    a: 'Feedback on individual submissions stays hidden until the organizers release results. Leaderboard visibility follows the stage configuration: hidden, delayed snapshots, or public.',
  },
  {
    q: 'What if we find a vulnerability in the platform itself?',
    a: 'Report it privately to the organizers immediately. Good-faith platform security reports are welcomed under the safe harbor and will not be penalized.',
  },
]

/** One accessible accordion row: a real button trigger (keyboard-native) with
 *  aria-expanded, and a region panel linked back to its trigger. The
 *  collapse runs on a CSS grid-row transition, no height measuring. */
function FaqItem({
  q,
  a,
  index,
  open,
  onToggle,
}: {
  q: string
  a: string
  index: number
  open: boolean
  onToggle: () => void
}) {
  const id = `faq-${index}`
  return (
    <div className={`faq-item${open ? ' is-open' : ''}`}>
      <h3 className="faq-q" style={{ margin: 0 }}>
        <button
          type="button"
          className="faq-trigger"
          aria-expanded={open}
          aria-controls={`${id}-panel`}
          id={`${id}-trigger`}
          onClick={onToggle}
        >
          <span>{q}</span>
          <svg
            className="faq-chevron"
            width="14"
            height="14"
            viewBox="0 0 14 14"
            fill="none"
            aria-hidden="true"
          >
            <path d="M3 5.5 L7 9.5 L11 5.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      </h3>
      <div
        className="faq-panel"
        id={`${id}-panel`}
        role="region"
        aria-labelledby={`${id}-trigger`}
      >
        <div className="faq-panel-inner">
          <p className="muted small">{a}</p>
        </div>
      </div>
    </div>
  )
}

function Faq() {
  const [openIndex, setOpenIndex] = useState<number | null>(null)
  return (
    <section className="scroll-reveal" aria-labelledby="faq-h" style={{ display: 'grid', gap: 12 }}>
      <SectionHeading num="06" title="Questions" note="from the rules" />
      <div>
        {FAQ.map((item, i) => (
          <FaqItem
            key={item.q}
            q={item.q}
            a={item.a}
            index={i}
            open={openIndex === i}
            onToggle={() => setOpenIndex(openIndex === i ? null : i)}
          />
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
      {/* Hero: the copy is split in two so the banner stand can sit between
          the title block and the description on narrow screens, while the
          desktop grid keeps the two-column layout. */}
      <section className="landing-hero" aria-labelledby="hero-h">
        <div className="landing-hero-copy">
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
        </div>
        <div className="landing-hero-illustration landing-reveal landing-d4">
          <FlagIllustration />
        </div>
        <div className="landing-hero-copy">
          <p className="landing-desc landing-reveal landing-d3">
            Hunt bugs, trace root causes, repair the app, and capture optional CTF flags for
            capped bonus points.
          </p>
          <div className="landing-ctas landing-reveal landing-d4">
            <Link to="/login" className="btn btn-primary">
              Enter Competition
            </Link>
            <a href="#how-it-works" className="btn btn-ghost">
              How it works
            </a>
          </div>
          {DEMO_MODE && (
            <p className="muted small mono" style={{ marginTop: 10 }}>
              Demo workspace uses sample data. No account is required.{' '}
              <Link to="/arena/overview" className="landing-text-link" style={{ fontSize: 13 }}>
                Open demo workspace
              </Link>
            </p>
          )}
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
                Registration runs through the club. Organizers create your account; sign in,
                accept the rules, and the dashboard takes over: your current level, announcements
                and your assignment live there.
              </p>
              <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 14 }}>
                <Link to="/login" className="btn btn-primary">Enter Competition</Link>
                <Link to="/rules" className="btn btn-ghost">Read Full Rules</Link>
              </div>
            </div>
            <div className="ruled panel-2" style={{ padding: '6px 16px' }}>
              <div className="kv-row">
                <span className="kv-key">Stage flow</span>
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
