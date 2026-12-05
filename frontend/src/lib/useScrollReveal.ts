import { useLayoutEffect } from 'react'

function smoothstep(edge0: number, edge1: number, x: number): number {
  const span = edge1 - edge0
  if (Math.abs(span) < 0.001) return x >= edge1 ? 1 : 0
  const t = Math.max(0, Math.min(1, (x - edge0) / span))
  return t * t * (3 - 2 * t)
}

/**
 * Drives continuous, bidirectional scroll-in (fade in) and scroll-out (fade out)
 * animations on every `.scroll-reveal` element in the current view.
 *
 * Visibility is computed on `requestAnimationFrame` from each element's live
 * viewport bounds via CSS custom properties (`--scroll-vis`, `--scroll-shift`,
 * `--scroll-scale`) with zero React re-renders. Keyboard `:focus-within` and
 * `prefers-reduced-motion: reduce` always keep elements fully visible.
 */
export function useScrollReveal(routeKey?: string): void {
  useLayoutEffect(() => {
    if (typeof window === 'undefined') return
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)')

    let rafId = 0
    let active = false
    let elements: HTMLElement[] = []

    const refreshElements = () => {
      elements = Array.from(document.querySelectorAll<HTMLElement>('.scroll-reveal'))
    }

    const clearStyles = () => {
      document.documentElement.classList.remove('js-reveal')
      for (const el of elements) {
        el.style.removeProperty('--scroll-vis')
        el.style.removeProperty('--scroll-shift')
        el.style.removeProperty('--scroll-scale')
      }
    }

    const update = () => {
      rafId = 0
      if (!active) return

      const vh = window.innerHeight || 800
      const headerH = 56
      const enterSpan = Math.min(340, Math.max(150, vh * 0.38))
      const exitSpan = Math.min(340, Math.max(160, vh * 0.38))

      const docEl = document.documentElement
      const remainingBottom = Math.max(0, docEl.scrollHeight - (window.scrollY + vh))
      const nearDocBottom = remainingBottom < 120 ? 1 - remainingBottom / 120 : 0

      for (const el of elements) {
        const rect = el.getBoundingClientRect()

        // Scroll in from bottom edge (or full visibility once cleanly inside viewport)
        const enterByTop = smoothstep(vh - 6, vh - enterSpan, rect.top)
        const enterByBottom = smoothstep(vh + 16, vh - 36, rect.bottom)
        let enter = Math.max(enterByTop, enterByBottom)

        // Ensure lower elements near document bottom reach full opacity at scroll end
        if (nearDocBottom > 0 && rect.top < vh - 24) {
          enter = Math.max(enter, nearDocBottom)
        }

        // Scroll out toward the sticky top header (preserving tall reading sections)
        const exitByBottom = smoothstep(headerH + 14, headerH + exitSpan, rect.bottom)
        const exitByTop = smoothstep(headerH - 16, headerH + 140, rect.top)
        const exit = Math.max(exitByBottom, exitByTop)

        const vis = Math.max(0, Math.min(1, Math.min(enter, exit)))

        let shift = 0
        if (enter < 1 && enter <= exit) {
          shift = (1 - enter) * 32
        } else if (exit < 1) {
          shift = -(1 - exit) * 26
        }

        const scale = 0.978 + 0.022 * vis

        el.style.setProperty('--scroll-vis', vis.toFixed(3))
        el.style.setProperty('--scroll-shift', `${shift.toFixed(2)}px`)
        el.style.setProperty('--scroll-scale', scale.toFixed(4))
      }
    }

    const schedule = () => {
      if (!active) return
      if (!rafId) rafId = requestAnimationFrame(update)
    }

    const start = () => {
      if (active) return
      active = true
      document.documentElement.classList.add('js-reveal')
      refreshElements()
      update()
    }

    const stop = () => {
      active = false
      if (rafId) {
        cancelAnimationFrame(rafId)
        rafId = 0
      }
      clearStyles()
    }

    const onMotionChange = () => {
      if (mq.matches) {
        stop()
      } else {
        start()
      }
    }

    if (!mq.matches) {
      start()
    }

    window.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule, { passive: true })
    mq.addEventListener('change', onMotionChange)

    const mainEl = document.getElementById('main') ?? document.body
    let mutationObserver: MutationObserver | null = null
    if (typeof MutationObserver !== 'undefined') {
      mutationObserver = new MutationObserver(() => {
        refreshElements()
        schedule()
      })
      mutationObserver.observe(mainEl, { childList: true, subtree: true })
    }

    let resizeObserver: ResizeObserver | null = null
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        schedule()
      })
      resizeObserver.observe(document.body)
    }

    return () => {
      stop()
      window.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      mq.removeEventListener('change', onMotionChange)
      mutationObserver?.disconnect()
      resizeObserver?.disconnect()
    }
  }, [routeKey])
}
