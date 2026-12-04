// Policy guard for the Vite 8 middlewareMode test servers (PR #124 follow-up).
//
// Mechanism (proven in the installed Vite 8 dist during the PR #124 review):
// middlewareMode alone still builds a REAL WebSocket server per call site;
// only config.server.ws === false short-circuits createWebSocketServer
// (hmr: false merely skips the legacy-option migration, it does not stop the
// ws server). Those per-suite ws servers were the teardown-flake source swept
// out of frontend/tests in PR #124 (22 call sites across 21 files), so the
// policy is: every createServer({ server: { middlewareMode: true } }) call
// site in this tree MUST pass ws: false.
//
// This guard fails when a new suite copies an older createServer block
// without ws: false — the exact copy-paste drift the sweep worried about —
// the same way ci.yml's backend-test-matrix-guard fails when a backend test
// file exists but the shard matrix never runs it. The rationale lives at the
// shared call site (render/harness.mjs startHarness); keep it there.
//
// Implementation note: options are read from the SOURCE TEXT (comments,
// strings and regex literals stripped, braces matched), not by importing the
// suites — the guard must see the options a suite would pass even while that
// suite itself cannot start.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join, relative } from 'node:path'

const TESTS_ROOT = fileURLToPath(new URL('.', import.meta.url))
const GUARD_FILE = fileURLToPath(import.meta.url)

// The PR #124 sweep landed 22 middlewareMode createServer call sites (21
// suite files + the shared render harness). If this floor ever fails, the
// scanner below broke and the policy check would pass vacuously — fix the
// scanner; only lower the floor when call sites were removed intentionally.
const KNOWN_CALL_SITE_FLOOR = 22

/** Regex literals are legal where an expression can start. */
function regexAllowedAfter(lastSignificant) {
  if (lastSignificant === '') return true
  return '([{,;=:!&|?+-*%~^<>/'.includes(lastSignificant)
}

/**
 * Replace comments, string/template literals and regex literals with
 * equivalents that preserve line count, so brace matching and line numbers
 * stay exact while only real code tokens survive. Without this, a `//` or
 * unbalanced brace inside a comment or URL string would desync the scan.
 */
function stripCommentsAndStrings(src) {
  let out = ''
  let lastSignificant = ''
  const n = src.length
  let i = 0
  while (i < n) {
    const c = src[i]
    const next = src[i + 1]
    if (c === '/' && next === '/') {
      while (i < n && src[i] !== '\n') i++
      out += '\n'
      continue
    }
    if (c === '/' && next === '*') {
      let newlines = 0
      i += 2
      while (i < n && !(src[i] === '*' && src[i + 1] === '/')) {
        if (src[i] === '\n') newlines++
        i++
      }
      i += 2
      out += ' ' + '\n'.repeat(newlines)
      continue
    }
    if (c === "'" || c === '"' || c === '`') {
      const quote = c
      let newlines = 0
      i++
      while (i < n && src[i] !== quote) {
        if (src[i] === '\\') i++
        if (src[i] === '\n') newlines++
        i++
      }
      i++
      out += "''" + '\n'.repeat(newlines)
      lastSignificant = "'"
      continue
    }
    if (c === '/' && regexAllowedAfter(lastSignificant)) {
      // Regex literal: body (with [...] classes and \ escapes), then flags.
      i++
      let inClass = false
      while (i < n && (inClass || src[i] !== '/')) {
        if (src[i] === '\\') i++
        else if (src[i] === '[') inClass = true
        else if (src[i] === ']') inClass = false
        i++
      }
      i++
      while (i < n && /[a-z]/i.test(src[i])) i++
      out += '/'
      lastSignificant = '/'
      continue
    }
    if (!/\s/.test(c)) lastSignificant = c
    out += c
    i++
  }
  return out
}

/** Index of the '}' matching the '{' at start, or -1. */function matchBrace(src, start) {
  let depth = 0
  for (let i = start; i < src.length; i++) {
    if (src[i] === '{') depth++
    else if (src[i] === '}') {
      depth--
      if (depth === 0) return i
    }
  }
  return -1
}

/**
 * Every createServer(...) call site's options object. Only call sites count:
 * the identifier must be followed by '(' (skips the import binding), and the
 * first argument must be the options object literal.
 */
function findCallSiteOptions(src) {
  const sites = []
  let idx = src.indexOf('createServer')
  while (idx !== -1) {
    let j = idx + 'createServer'.length
    while (j < src.length && /\s/.test(src[j])) j++
    if (src[j] === '(') {
      let open = j + 1
      while (open < src.length && /\s/.test(src[open])) open++
      if (src[open] === '{') {
        const close = matchBrace(src, open)
        if (close !== -1) sites.push(src.slice(open, close + 1))
      }
    }
    idx = src.indexOf('createServer', idx + 'createServer'.length)
  }
  return sites
}

/**
 * The violation for one options object, or null when compliant. The policy
 * fires only on middlewareMode: true call sites (the flake precondition);
 * server: { ... } is located by brace matching, not a greedy regex, so
 * sibling options (appType, logLevel, plugins) cannot hide the ws check.
 */
function wsPolicyViolation(options) {
  if (!/\bmiddlewareMode\s*:\s*true\b/.test(options)) return null
  const m = /\bserver\s*:\s*\{/.exec(options)
  if (!m) return 'passes middlewareMode: true but has no `server:` options object at all'
  const subOpen = m.index + m[0].length - 1
  const subClose = matchBrace(options, subOpen)
  const sub = options.slice(subOpen, subClose + 1)
  if (!/\bws\s*:\s*false\b/.test(sub)) {
    return 'passes middlewareMode: true without `ws: false` in the `server:` options'
  }
  return null
}

async function* walkMjs(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) {
      yield* walkMjs(full)
      continue
    }
    if (entry.name.endsWith('.mjs')) yield full
  }
}

test('every middlewareMode createServer call site in frontend/tests sets ws: false (PR #124 policy)', async () => {
  const offenders = []
  let callSites = 0
  for await (const file of walkMjs(TESTS_ROOT)) {
    if (file === GUARD_FILE) continue
    const raw = await readFile(file, 'utf8')
    const src = stripCommentsAndStrings(raw)
    for (const options of findCallSiteOptions(src)) {
      callSites++
      const violation = wsPolicyViolation(options)
      if (violation) {
        offenders.push(`${relative(TESTS_ROOT, file)}: ${violation} (Vite 8 builds a real WebSocket server for middlewareMode unless server.ws === false; hmr: false does NOT stop it — that was the PR #124 flake source). Add ws: false to the server options; see render/harness.mjs startHarness for the rationale.`)
      }
    }
  }
  assert.ok(
    callSites >= KNOWN_CALL_SITE_FLOOR,
    `the scan saw only ${callSites} createServer call sites but at least ${KNOWN_CALL_SITE_FLOOR} exist in this tree — the stripper/scanner broke and the policy check would pass vacuously. Fix the scanner; do not lower this floor.`,
  )
  assert.deepEqual(offenders, [], `middlewareMode createServer call sites violate the ws: false policy:\n  ${offenders.join('\n  ')}`)
})

// Exported so a probe can audit the scan itself (per-file site counts);
// node --test files may export beyond their tests.
export { stripCommentsAndStrings, findCallSiteOptions, wsPolicyViolation }
