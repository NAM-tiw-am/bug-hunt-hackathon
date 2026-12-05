import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { PublicEvent, TimeResponse } from '../lib/types'
import { clockOffset, fmtDateTime, proposedDateLabel } from '../lib/format'
import { CountdownTimer, ErrorBanner, LoadingLine, Panel, SectionHeading, StatusChip, useNowTick } from '../ui/components'
import { FlagIcon, ShieldIcon, TerminalCaretIcon } from '../ui/icons'

const EVENT_DATE_LINE = 'Proposed date: 6 December 2026, Asia/Kolkata (IST)'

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

/* ---------- physics-driven flag illustration ---------- */

const CLOTH_COLS = 19
const CLOTH_ROWS = 7
const HOIST_X = 110
const HOIST_TOP_Y = 48
const REST_DX = 7.9
const REST_DY = 15.8

interface ClothParticle {
  x: number
  y: number
  px: number
  py: number
  pinned: boolean
  pinX: number
  pinY: number
}

interface ClothConstraint {
  a: number
  b: number
  rest: number
  stiffness: number
}

function createClothSim() {
  const particles: ClothParticle[] = []
  const constraints: ClothConstraint[] = []
  const idx = (c: number, r: number) => r * CLOTH_COLS + c

  for (let r = 0; r < CLOTH_ROWS; r++) {
    for (let c = 0; c < CLOTH_COLS; c++) {
      // Slight initial natural sag toward the trailing swallowtail edge
      const u = c / (CLOTH_COLS - 1)
      const x = HOIST_X + c * REST_DX
      const y = HOIST_TOP_Y + r * REST_DY + Math.sin(u * Math.PI) * 1.8
      particles.push({
        x,
        y,
        px: x,
        py: y,
        pinned: c === 0,
        pinX: HOIST_X,
        pinY: HOIST_TOP_Y + r * REST_DY,
      })
    }
  }

  const addLink = (a: number, b: number, stiffness: number) => {
    const dx = particles[b].x - particles[a].x
    const dy = particles[b].y - particles[a].y
    constraints.push({ a, b, rest: Math.hypot(dx, dy), stiffness })
  }

  for (let r = 0; r < CLOTH_ROWS; r++) {
    for (let c = 0; c < CLOTH_COLS; c++) {
      if (c + 1 < CLOTH_COLS) addLink(idx(c, r), idx(c + 1, r), 0.96)
      if (r + 1 < CLOTH_ROWS) addLink(idx(c, r), idx(c, r + 1), 0.94)
      if (c + 1 < CLOTH_COLS && r + 1 < CLOTH_ROWS) {
        addLink(idx(c, r), idx(c + 1, r + 1), 0.55)
        addLink(idx(c + 1, r), idx(c, r + 1), 0.55)
      }
      if (c + 2 < CLOTH_COLS) addLink(idx(c, r), idx(c + 2, r), 0.34)
      if (r + 2 < CLOTH_ROWS) addLink(idx(c, r), idx(c, r + 2), 0.28)
    }
  }

  return { particles, constraints, idx }
}

/** Catmull-Rom spline converted cleanly to SVG cubic Bezier commands. */
function pointsToSmoothCurve(pts: Array<{ x: number; y: number }>, moveFirst = true): string {
  if (pts.length < 2) return ''
  let d = moveFirst ? `M${pts[0].x.toFixed(2)} ${pts[0].y.toFixed(2)}` : ''
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)]
    const p1 = pts[i]
    const p2 = pts[i + 1]
    const p3 = pts[Math.min(pts.length - 1, i + 2)]
    const cp1x = p1.x + (p2.x - p0.x) / 6
    const cp1y = p1.y + (p2.y - p0.y) / 6
    const cp2x = p2.x - (p3.x - p1.x) / 6
    const cp2y = p2.y - (p3.y - p1.y) / 6
    d += ` C${cp1x.toFixed(2)} ${cp1y.toFixed(2)}, ${cp2x.toFixed(2)} ${cp2y.toFixed(2)}, ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`
  }
  return d
}

function FlagIllustration() {
  const reducedMotion = usePrefersReducedMotion()
  const svgRef = useRef<SVGSVGElement | null>(null)
  const clothRef = useRef<SVGPathElement | null>(null)
  const clipClothRef = useRef<SVGPathElement | null>(null)
  const weaveRef = useRef<SVGPathElement | null>(null)
  const topTrimRef = useRef<SVGPathElement | null>(null)
  const bottomTrimRef = useRef<SVGPathElement | null>(null)
  const foldGroupRef = useRef<SVGGElement | null>(null)
  const emblemRef = useRef<SVGGElement | null>(null)

  useEffect(() => {
    const sim = createClothSim()
    const foldEls: SVGPathElement[] = []

    if (foldGroupRef.current) {
      foldGroupRef.current.replaceChildren()
      for (let c = 0; c < CLOTH_COLS - 1; c++) {
        const p = document.createElementNS('http://www.w3.org/2000/svg', 'path')
        p.setAttribute('stroke', 'none')
        foldGroupRef.current.appendChild(p)
        foldEls.push(p)
      }
    }

    const pointer = { active: false, x: 0, y: 0, vx: 0, vy: 0 }

    const stepPhysics = (t: number, dt: number) => {
      const { particles, constraints, idx } = sim
      const dtSq = dt * dt
      const damping = 0.986
      const gust = Math.max(0, Math.sin(t * 0.62) * Math.sin(t * 1.07))

      for (let r = 0; r < CLOTH_ROWS; r++) {
        const v = r / (CLOTH_ROWS - 1)
        for (let c = 0; c < CLOTH_COLS; c++) {
          const p = particles[idx(c, r)]
          if (p.pinned) {
            p.x = p.pinX
            p.y = p.pinY
            p.px = p.pinX
            p.py = p.pinY
            continue
          }

          const u = c / (CLOTH_COLS - 1)
          const vx = (p.x - p.px) * damping
          const vy = (p.y - p.py) * damping

          // Traveling multi-harmonic aerodynamic flutter from hoist to swallowtail tips
          const envelope = Math.pow(u, 1.08)
          const wave1 = Math.sin(t * 4.8 - u * 7.6 + v * 0.55)
          const wave2 = Math.sin(t * 7.9 - u * 11.8 - v * 1.1) * 0.42
          const wave3 = Math.cos(t * 2.4 - u * 4.1 + v * 0.35) * 0.35
          const tailSnap = Math.sin(t * 10.4 - u * 14.2) * Math.pow(u, 2.2) * (0.28 + gust * 0.45)

          // Wind lifts horizontally and drives traveling vertical ripples; gravity pulls gently down
          const ax = 520 + gust * 190 + wave1 * 38 * envelope
          const ay = 26 + (wave1 * 185 + wave2 * 145 + wave3 * 95 + tailSnap * 210) * envelope

          let ix = 0
          let iy = 0
          if (pointer.active) {
            const dx = p.x - pointer.x
            const dy = p.y - pointer.y
            const distSq = dx * dx + dy * dy
            if (distSq < 2600) {
              const falloff = 1 - distSq / 2600
              ix = pointer.vx * 18 * falloff
              iy = (pointer.vy * 22 + (dy >= 0 ? 45 : -45)) * falloff
            }
          }

          p.px = p.x
          p.py = p.y
          p.x += vx + (ax + ix) * dtSq
          p.y += vy + (ay + iy) * dtSq
        }
      }

      pointer.vx *= 0.85
      pointer.vy *= 0.85

      // Constraint solver iterations for inextensible, fluid cloth
      for (let iter = 0; iter < 7; iter++) {
        for (let k = 0; k < constraints.length; k++) {
          const con = constraints[k]
          const pa = particles[con.a]
          const pb = particles[con.b]
          const dx = pb.x - pa.x
          const dy = pb.y - pa.y
          const dist = Math.hypot(dx, dy) || 0.0001
          const diff = ((dist - con.rest) / dist) * con.stiffness

          if (pa.pinned && pb.pinned) continue
          if (pa.pinned) {
            pb.x -= dx * diff
            pb.y -= dy * diff
          } else if (pb.pinned) {
            pa.x += dx * diff
            pa.y += dy * diff
          } else {
            const half = diff * 0.5
            pa.x += dx * half
            pa.y += dy * half
            pb.x -= dx * half
            pb.y -= dy * half
          }
        }
        // Keep column 1 softly aligned off the hoist spine so the fabric leaves cleanly
        for (let r = 0; r < CLOTH_ROWS; r++) {
          const p1 = particles[idx(1, r)]
          if (p1.x < HOIST_X + REST_DX * 0.85) p1.x = HOIST_X + REST_DX * 0.85
        }
      }
    }

    const renderCloth = () => {
      const { particles, idx } = sim
      const topPts: Array<{ x: number; y: number }> = []
      const bottomPts: Array<{ x: number; y: number }> = []

      for (let c = 0; c < CLOTH_COLS; c++) {
        topPts.push(particles[idx(c, 0)])
      }
      for (let c = CLOTH_COLS - 1; c >= 0; c--) {
        bottomPts.push(particles[idx(c, CLOTH_ROWS - 1)])
      }

      // Dynamic swallowtail notch pulled inward along the mid-row cloth line
      const midTail = particles[idx(CLOTH_COLS - 1, 3)]
      const midInner = particles[idx(CLOTH_COLS - 4, 3)]
      const notch = {
        x: midTail.x * 0.16 + midInner.x * 0.84,
        y: midTail.y * 0.4 + midInner.y * 0.6,
      }

      const topCurve = pointsToSmoothCurve(topPts, true)
      const bottomCurve = pointsToSmoothCurve(bottomPts, true)
      const bottomContinuation = pointsToSmoothCurve(bottomPts, false)
      const fullPennant = `${topCurve} L${notch.x.toFixed(2)} ${notch.y.toFixed(2)} L${bottomPts[0].x.toFixed(2)} ${bottomPts[0].y.toFixed(2)}${bottomContinuation} Z`

      clothRef.current?.setAttribute('d', fullPennant)
      clipClothRef.current?.setAttribute('d', fullPennant)
      weaveRef.current?.setAttribute('d', fullPennant)
      topTrimRef.current?.setAttribute('d', topCurve)
      bottomTrimRef.current?.setAttribute('d', bottomCurve)

      // 3D fabric fold-normal shading across each column strip
      for (let c = 0; c < CLOTH_COLS - 1; c++) {
        const el = foldEls[c]
        if (!el) continue
        const pTopA = particles[idx(c, 0)]
        const pTopB = particles[idx(c + 1, 0)]
        const pMidA = particles[idx(c, 3)]
        const pMidB = particles[idx(c + 1, 3)]
        const pBotA = particles[idx(c, CLOTH_ROWS - 1)]
        const pBotB = particles[idx(c + 1, CLOTH_ROWS - 1)]

        const dx = pMidB.x - pMidA.x
        const dy = pMidB.y - pMidA.y
        const slope = dy / Math.max(2, dx)
        const compress = Math.max(0, 1 - dx / REST_DX)

        if (slope > 0.03) {
          // Crease facing away from rim light -> deep pinkish-black fold shadow
          const alpha = Math.min(0.55, slope * 0.9 + compress * 0.45)
          el.setAttribute('fill', '#040207')
          el.setAttribute('fill-opacity', alpha.toFixed(3))
        } else {
          // Crest catching ambient violet/pink light
          const alpha = Math.min(0.32, Math.abs(slope) * 0.55 + compress * 0.28)
          el.setAttribute('fill', slope < -0.14 ? '#eb5293' : '#6c42b8')
          el.setAttribute('fill-opacity', alpha.toFixed(3))
        }

        const strip = `M${pTopA.x.toFixed(1)} ${(pTopA.y - 4).toFixed(1)} L${pTopB.x.toFixed(1)} ${(pTopB.y - 4).toFixed(1)} L${pBotB.x.toFixed(1)} ${(pBotB.y + 4).toFixed(1)} L${pBotA.x.toFixed(1)} ${(pBotA.y + 4).toFixed(1)} Z`
        el.setAttribute('d', strip)
      }

      // Lock the center cipher reticle directly to the live cloth surface
      if (emblemRef.current) {
        const pCenter = particles[idx(8, 3)]
        const pRight = particles[idx(10, 3)]
        const pLeft = particles[idx(6, 3)]
        const dx = pRight.x - pLeft.x
        const dy = pRight.y - pLeft.y
        const angle = (Math.atan2(dy, dx) * 180) / Math.PI
        const stretch = Math.min(1.03, Math.max(0.84, Math.hypot(dx, dy) / (REST_DX * 4)))
        emblemRef.current.setAttribute(
          'transform',
          `translate(${pCenter.x.toFixed(2)} ${pCenter.y.toFixed(2)}) rotate(${(angle * 0.78).toFixed(2)}) scale(${stretch.toFixed(3)} 1)`,
        )
      }
    }

    // Warm up physics so initial frame already has natural aerodynamic tension & drape
    for (let i = 0; i < 65; i++) {
      stepPhysics(i * 0.016, 0.016)
    }
    renderCloth()

    if (reducedMotion) return

    const svgEl = svgRef.current
    const onPointerMove = (e: PointerEvent) => {
      if (!svgEl) return
      const rect = svgEl.getBoundingClientRect()
      if (!rect.width || !rect.height) return
      const sx = ((e.clientX - rect.left) / rect.width) * 280
      const sy = ((e.clientY - rect.top) / rect.height) * 340
      pointer.vx = sx - (pointer.active ? pointer.x : sx)
      pointer.vy = sy - (pointer.active ? pointer.y : sy)
      pointer.x = sx
      pointer.y = sy
      pointer.active = true
    }
    const onPointerLeave = () => {
      pointer.active = false
    }

    svgEl?.addEventListener('pointermove', onPointerMove)
    svgEl?.addEventListener('pointerleave', onPointerLeave)

    let rafId = 0
    let lastMs = performance.now()
    let simTime = 1.04

    const tick = (nowMs: number) => {
      const dt = Math.min(0.024, Math.max(0.004, (nowMs - lastMs) / 1000))
      lastMs = nowMs
      simTime += dt
      stepPhysics(simTime, dt)
      renderCloth()
      rafId = requestAnimationFrame(tick)
    }

    rafId = requestAnimationFrame(tick)
    return () => {
      cancelAnimationFrame(rafId)
      svgEl?.removeEventListener('pointermove', onPointerMove)
      svgEl?.removeEventListener('pointerleave', onPointerLeave)
    }
  }, [reducedMotion])

  return (
    <svg
      ref={svgRef}
      viewBox="0 0 280 340"
      width={300}
      height={364}
      fill="none"
      aria-hidden="true"
      style={{ maxWidth: '100%', height: 'auto', touchAction: 'pan-y' }}
    >
      <defs>
        {/* Tactical hex-circuit weave in ultraviolet and rose-pink */}
        <pattern id="sciFiWeave" width="12" height="12" patternUnits="userSpaceOnUse">
          <path d="M0 3h6l3 3-3 3H0" stroke="#5a3880" strokeWidth="0.9" opacity="0.52" />
          <path d="M6 0v3M6 9v3" stroke="#8558c4" strokeWidth="0.9" opacity="0.34" />
          <rect x="8.5" y="5.5" width="1.3" height="1.3" fill="var(--pink)" opacity="0.4" />
        </pattern>

        <clipPath id="pennantClip">
          <path ref={clipClothRef} d="M110 48 L252 48 L230 95 L252 142 L110 142 Z" />
        </clipPath>
      </defs>

      {/* Architectural plate corner registration ticks */}
      <path d="M18 28V16h12M262 314v12h-12" stroke="var(--line-strong)" strokeWidth="1" opacity="0.7" />

      {/* Ground calibration datum plane with endpoint crosshairs */}
      <line x1="42" y1="312" x2="228" y2="312" stroke="var(--line-strong)" strokeWidth="1.2" />
      <path d="M38 312h8M42 308v8" stroke="var(--purple)" strokeWidth="1.2" />
      <path d="M224 312h8M228 308v8" stroke="var(--pink)" strokeWidth="1.2" />
      <line x1="68" y1="312" x2="68" y2="316" stroke="var(--line-strong)" strokeWidth="1" />
      <line x1="140" y1="312" x2="140" y2="316" stroke="var(--line-strong)" strokeWidth="1" />
      <line x1="184" y1="312" x2="184" y2="316" stroke="var(--line-strong)" strokeWidth="1" />

      {/* Armored chamfered pedestal: pinkish-black plinth, bevel riser, collar clamp */}
      <polygon points="60,312 68,295 140,295 148,312" fill="#0d0811" stroke="var(--line-strong)" strokeWidth="1.1" />
      <rect x="74" y="302" width="16" height="3" fill="var(--pink)" />
      <rect x="95" y="302" width="18" height="3" fill="var(--gold)" />
      <rect x="118" y="302" width="16" height="3" fill="var(--purple)" />

      <polygon points="82,295 90,273 118,273 126,295" fill="#170f1d" stroke="#5e3a6e" strokeWidth="1.1" />
      <line x1="92" y1="278" x2="116" y2="278" stroke="var(--line)" strokeWidth="1" />
      <line x1="88" y1="288" x2="120" y2="288" stroke="var(--line)" strokeWidth="1" />

      {/* Mast locking collar clamp */}
      <rect x="94" y="263" width="20" height="10" fill="#1f1426" stroke="var(--pink)" strokeWidth="1" />
      <rect x="97" y="266.5" width="3" height="3" fill="var(--pink)" />
      <rect x="108" y="266.5" width="3" height="3" fill="var(--gold)" />

      {/* Anodized pinkish-black & amethyst mast */}
      <rect x="101" y="36" width="6" height="227" fill="#211428" />
      <rect x="102.2" y="36" width="3.6" height="227" fill="#7c56a8" />
      <rect x="103.5" y="36" width="1.1" height="227" fill="var(--paper)" />

      {/* Halyard clamp collars and rigging lines */}
      <rect x="98" y="46" width="12" height="4" fill="#211428" stroke="var(--purple)" strokeWidth="0.9" />
      <rect x="98" y="150" width="12" height="4" fill="#211428" stroke="var(--purple)" strokeWidth="0.9" />
      <line x1="104" y1="35" x2="110" y2="48" stroke="#7c56a8" strokeWidth="1" />
      <line x1="104" y1="152" x2="110" y2="142.8" stroke="#7c56a8" strokeWidth="1" />

      {/* Faceted octahedral beacon finial */}
      <polygon points="104,11 112,24 104,35 96,24" fill="#180f20" stroke="var(--purple)" strokeWidth="1.2" />
      <polygon points="104,11 112,24 104,24" fill="var(--pink)" opacity="0.92" />
      <polygon points="104,17.5 108,24 104,30 100,24" fill="var(--gold)" />

      {/* Physics-driven swallowtail pennant */}
      <path ref={clothRef} d="M110 48 L252 48 L230 95 L252 142 L110 142 Z" fill="#0d0811" stroke="#5b396c" strokeWidth="1.1" />

      {/* Hex-circuit weave overlay */}
      <path ref={weaveRef} d="M110 48 L252 48 L230 95 L252 142 L110 142 Z" fill="url(#sciFiWeave)" />

      {/* Real-time 3D fold shading driven by cloth surface slopes */}
      <g ref={foldGroupRef} clipPath="url(#pennantClip)" />

      {/* Static hoist spine anchor strip */}
      <polygon points="110,48 117,48 117,142.8 110,142.8" fill="#3a2047" />
      <rect x="110" y="48.5" width="7" height="3" fill="var(--pink)" />
      <rect x="110" y="139.5" width="7" height="3" fill="var(--gold)" />

      {/* Leading rose-pink upper edge & muted champagne-gold lower edge */}
      <path ref={topTrimRef} d="M110 48 L252 48" stroke="var(--pink)" strokeWidth="2.4" strokeLinecap="round" />
      <path ref={bottomTrimRef} d="M252 142 L110 142" stroke="var(--gold)" strokeWidth="1.9" strokeLinecap="round" />

      {/* Angled cyber-shield reticle & champagne-gold cipher sigil locked to local cloth node */}
      <g ref={emblemRef} transform="translate(174 95)">
        <polygon
          points="-28,-16 28,-16 36,0 28,16 -28,16 -36,0"
          fill="#120b17"
          fillOpacity="0.88"
          stroke="var(--purple)"
          strokeWidth="1.2"
        />
        <path d="M-32 -10l4-6h10M32 10l-4 6h-10" stroke="var(--pink)" strokeWidth="1.6" />
        <text
          x="0"
          y="7"
          fontFamily="'IBM Plex Mono', ui-monospace, monospace"
          fontSize="20"
          fill="var(--gold)"
          textAnchor="middle"
          fontWeight="600"
          letterSpacing="0.04em"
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
    <div className="landing-reveal landing-d5">
      <section className="panel scroll-reveal" aria-label="Live event status">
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
    </div>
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

  return (
    <div className="wrap page stack-lg">
      {/* Hero: the copy is split in two so the banner stand can sit between
          the title block and the description on narrow screens, while the
          desktop grid keeps the two-column layout. */}
      <section className="landing-hero scroll-reveal" aria-labelledby="hero-h">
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
