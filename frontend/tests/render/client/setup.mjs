// Client-render tier (PDF-MAJ-5): a real DOM via happy-dom in which the PAGE
// COMPONENT's own event handlers and its real React Query queries/mutations
// execute against a stubbed fetch.
//
// Why a second tier: the SSR string-render suites above this directory
// prefetch queries with the TEST's own queryFn before renderToString, so a
// component whose query key/URL drifts never notices, and no event ever
// fires (effects do not run in a server render). This tier is the opposite
// contract: the component mounts, ITS queryFn runs (the fetch stub only
// answers at the HTTP seam), the operator's clicks/typing flow through the
// component's real handlers, and the recorded wire log plus the resulting
// DOM are the assertions. Handlers are never swapped or mocked here.
//
// Recipe proven in this repo: React 19.3.1 + happy-dom 21.0.4 + node --test.
// Two happy-dom v21 caveats:
//   1. dispatch events constructed from the WINDOW's own event classes
//      (new win.MouseEvent(...)), not the Node globals, so bubbling and
//      isTrusted behave; React's delegated listeners live on the mount
//      container, so every dispatched event bubbles from the target to it.
//   2. happy-dom globals must exist BEFORE react-dom/client is imported
//      (see happy-dom-globals.mjs - it is this file's first import).
//
// TSX sources are still loaded through the harness's Vite SSR server (Node
// cannot import .tsx), while react/react-dom/react-query are the same
// node_modules instances the SSR suites already share with Vite.

import './happy-dom-globals.mjs'
import * as React from 'react'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { win } from './happy-dom-globals.mjs'

export { win, act, React, QueryClient, createRoot }

/**
 * The saved fetch and the active recorder, per test. installFetchStub
 * replaces globalThis.fetch (which at that point is happy-dom's Window
 * fetch); uninstallFetchStub restores it.
 */
let savedFetch = null

/**
 * Install a fetch stub: routes map a method + URL (string or RegExp) to a
 * status + payload. Every request is recorded as { method, url, status,
 * body } so tests assert what the COMPONENT asked for, never a mocked
 * handler's own bookkeeping. A route body may be a function evaluated per
 * request (stateful stubs: the refetch after a mutation answers the mutated
 * state). Routes are matched most-recently-added first.
 *
 * A 500-status route renders the component's real error envelope path
 * (PDF-MIN-29): the stub answers ok:false and api() normalizes it into the
 * ApiRequestError the page must surface.
 */
export function installFetchStub(routes) {
  savedFetch = globalThis.fetch
  const calls = []
  globalThis.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : String(input?.url ?? input)
    const method = (init?.method ?? 'GET').toUpperCase()
    const handler = [...routes]
      .reverse()
      .find((r) => (typeof r.url === 'string' ? r.url === url : r.url.test(url)) && (r.method ?? 'GET') === method)
    const status = handler?.status ?? (handler ? 200 : 500)
    calls.push({ method, url, status, body: init?.body })
    const payload = handler ? (typeof handler.body === 'function' ? handler.body() : handler.body) : null
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: new Map(),
      json: async () => payload,
    }
  }
  return calls
}

/** Restore the fetch that was installed before installFetchStub. */
export function uninstallFetchStub() {
  if (savedFetch !== null) globalThis.fetch = savedFetch
  savedFetch = null
}

/** A fresh React Query client: no retries, no retention (tests own the cache). */
export function makeQueryClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } })
}

/**
 * Mount an element inside the providers the page needs: a QueryClientProvider
 * when a queryClient is passed, and a MemoryRouter when path is given
 * (mounting the element AT that path so useParams works; pass route to mount
 * it on a route pattern like '/review/items/:itemId'). Returns handles for
 * querying the DOM, acting on it, and tearing down.
 */
export async function mountPage(element, { queryClient, path, route } = {}) {
  const container = win.document.createElement('div')
  win.document.body.appendChild(container)
  const root = createRoot(container)
  let routed = element
  if (path !== undefined) {
    routed = React.createElement(
      MemoryRouter,
      { initialEntries: [path] },
      React.createElement(Routes, null, React.createElement(Route, { path: route ?? path, element })),
    )
  }
  const tree = queryClient ? React.createElement(QueryClientProvider, { client: queryClient }, routed) : routed
  await act(async () => root.render(tree))
  await flush()

  const $ = (sel) => container.querySelector(sel)
  const $$ = (sel) => [...container.querySelectorAll(sel)]
  return {
    root,
    container,
    $,
    $$,
    /** Text content with SSR-style comment separators removed. */
    text: () => container.textContent.replaceAll('<!-- -->', ''),
    unmount: async () => {
      await act(async () => root.unmount())
      container.remove()
    },
  }
}

/**
 * Flush pending work inside the act environment until it stays quiet.
 *
 * Reaching a settled DOM here crosses several macrotask phases: react-query
 * v5 batches observer notifications behind setTimeout(0) (query-core's
 * systemSetTimeoutZero), react-dom's concurrent scheduler drains through its
 * own port, and the provider's selection effects then queue further updates.
 * A single microtask yield let the act scope resolve before that chain
 * landed, so waitFor() needed dozens of iterations to observe each step -
 * and occasionally exhausted its budget entirely (the flaky "initial list
 * should select A" failures). Pumping the event loop a fixed number of times
 * INSIDE the act scope keeps the scope alive across the whole chain, so every
 * deferred update lands deterministically within one or two flushes (and
 * inside act, so React logs no stray "not wrapped in act" warnings).
 */
export async function flush() {
  await act(async () => {
    for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve))
  })
}

/**
 * Set an input/select/textarea value the way React's change detection
 * requires (prototype setter bypasses React's instance-level value tracker,
 * so the dispatched event is seen as a real user edit) and dispatch the
 * native event React's onChange listens for: 'input' for text-like fields
 * and ranges, 'change' for selects.
 */
export async function type(el, value) {
  if (!el) throw new Error('client harness: type() called without an element')
  const proto =
    el.tagName === 'TEXTAREA'
      ? win.HTMLTextAreaElement.prototype
      : el.tagName === 'SELECT'
        ? win.HTMLSelectElement.prototype
        : win.HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value)
  const eventName = el.tagName === 'SELECT' ? 'change' : 'input'
  await act(async () => {
    el.dispatchEvent(new win.Event(eventName, { bubbles: true }))
  })
  await flush()
}

/** Click through the component's real onClick handler (enabled controls only:
 * disabled buttons dispatch no click, matching browsers). */
export async function click(el) {
  if (!el) throw new Error('client harness: click() called without an element')
  await act(async () => {
    el.dispatchEvent(new win.MouseEvent('click', { bubbles: true, cancelable: true }))
  })
  await flush()
}

/**
 * Submit a form by dispatching the submit event React's onSubmit listens for
 * (cancelable, so the handler's e.preventDefault() suppresses any native
 * navigation). This is the Enter-key path; clicking the submit button would
 * additionally route through happy-dom's own form-submission machinery.
 */
export async function submit(formEl) {
  if (!formEl) throw new Error('client harness: submit() called without a form element')
  await act(async () => {
    formEl.dispatchEvent(new win.Event('submit', { bubbles: true, cancelable: true }))
  })
  await flush()
}
