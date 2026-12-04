// Happy-dom globals — MUST be imported before react-dom/client.
//
// react-dom/client probes the DOM at module load (canUseDOM, "oninput" in
// document, ...) to choose its change-detection strategy. ESM import order
// is static, so this module is imported FIRST in setup.mjs: by the time
// react-dom/client evaluates, the happy-dom document/window globals exist
// and React runs its real input-event pipeline (without it, React falls
// back to the IE8 propertychange polyfill and dispatched input/change
// events never reach onChange).
//
// Idempotent: node --test may keep several suites in one process.
import { Window } from 'happy-dom'

const installed = Symbol.for('bhctf.clientTestHarnessGlobals')

if (!globalThis[installed]) {
  globalThis[installed] = true
  globalThis.IS_REACT_ACT_ENVIRONMENT = true

  const win = new Window({ url: 'http://localhost/' })

  for (const k of [
    'window',
    'document',
    'Event',
    'CustomEvent',
    'KeyboardEvent',
    'MouseEvent',
    'HTMLElement',
    'HTMLInputElement',
    'HTMLTextAreaElement',
    'HTMLSelectElement',
    'HTMLFormElement',
    'Element',
    'Node',
    'getComputedStyle',
    'requestAnimationFrame',
    'cancelAnimationFrame',
    'localStorage',
    'sessionStorage',
    'MutationObserver',
    'ResizeObserver',
    'scrollTo',
    'scrollIntoView',
    'alert',
    'confirm',
  ]) {
    try {
      Object.defineProperty(globalThis, k, { value: win[k] ?? win, configurable: true, writable: true })
    } catch {}
  }
  Object.defineProperty(globalThis, 'navigator', { value: win.navigator, configurable: true })
}

// Re-export the process-wide window so tests drive the same DOM React rendered.
const win = globalThis.window
export { win }
