// Issue #107 regression: the admin audit "Load more" control must never ask
// the backend for more rows than the server allows. The backend caps the
// audit listing at MAX_AUDIT_PAGE_SIZE = 500 (backend/app/routers/admin.py);
// the frontend pins the step (PAGE_SIZES.audit = 100) and the clamp
// (PAGE_SIZES.auditCap = 500) in frontend/src/admin/helpers.ts, and the
// Dashboard AuditSection grows the view with
// Math.min(PAGE_SIZES.auditCap, l + PAGE_SIZES.audit) while disabling the
// button at >= PAGE_SIZES.auditCap.
//
// Values are parsed from the real sources (fs + regex, no build step, no
// extra dependencies — same style as the source pins in
// tests/render/*.test.mjs) and cross-checked against each other, plus a pure
// unit check of the Load-more recurrence.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const HELPERS_PATH = fileURLToPath(new URL('../src/admin/helpers.ts', import.meta.url))
const BACKEND_ADMIN_PATH = fileURLToPath(new URL('../../backend/app/routers/admin.py', import.meta.url))
const DASHBOARD_PATH = fileURLToPath(new URL('../src/pages/admin/Dashboard.tsx', import.meta.url))
const MALPRACTICE_PATH = fileURLToPath(new URL('../src/pages/admin/Malpractice.tsx', import.meta.url))

function readSource(path) {
  return readFile(path, 'utf8')
}

function lineOf(src, index) {
  return src.slice(0, index).split('\n').length
}

/** Parse { audit, auditCap } out of the PAGE_SIZES const in helpers.ts. */
async function parsePageSizes() {
  const src = await readSource(HELPERS_PATH)
  const block = src.match(/export const PAGE_SIZES\s*=\s*\{([\s\S]*?)\} as const/)
  assert.ok(
    block,
    'frontend/src/admin/helpers.ts no longer declares `export const PAGE_SIZES = { ... } as const` — update this test to the new shape',
  )
  // `\baudit:` cannot match inside `auditCap:` (no colon directly after "audit").
  const audit = block[1].match(/\baudit:\s*(\d+)/)
  const auditCap = block[1].match(/\bauditCap:\s*(\d+)/)
  assert.ok(audit, 'PAGE_SIZES.audit (the Load-more step) is missing from helpers.ts')
  assert.ok(auditCap, 'PAGE_SIZES.auditCap (the Load-more clamp) is missing from helpers.ts')
  return { audit: Number(audit[1]), auditCap: Number(auditCap[1]), src }
}

/** Parse MAX_AUDIT_PAGE_SIZE out of the backend admin router. */
async function parseBackendCap() {
  const src = await readSource(BACKEND_ADMIN_PATH)
  const cap = src.match(/^MAX_AUDIT_PAGE_SIZE\s*=\s*(\d+)\s*$/m)
  assert.ok(
    cap,
    'backend/app/routers/admin.py no longer declares MAX_AUDIT_PAGE_SIZE = <int> — update this test to the new shape',
  )
  return { cap: Number(cap[1]), src }
}

test('PAGE_SIZES pins the audit step to 100 and the clamp to 500 (issue #107)', async () => {
  const { audit, auditCap } = await parsePageSizes()
  assert.equal(audit, 100, `PAGE_SIZES.audit must stay 100 (found ${audit}) — it is the Load-more step`)
  assert.equal(auditCap, 500, `PAGE_SIZES.auditCap must stay 500 (found ${auditCap}) — it is the Load-more clamp`)
})

test('the backend audit listing cap MAX_AUDIT_PAGE_SIZE stays 500 (issue #107)', async () => {
  const { cap } = await parseBackendCap()
  assert.equal(
    cap,
    500,
    `MAX_AUDIT_PAGE_SIZE in backend/app/routers/admin.py must stay 500 (found ${cap})`,
  )
})

test('frontend and backend agree on the cap, and the step never exceeds it', async () => {
  const { audit, auditCap } = await parsePageSizes()
  const { cap } = await parseBackendCap()
  assert.equal(
    auditCap,
    cap,
    `PAGE_SIZES.auditCap (${auditCap}) must equal the backend MAX_AUDIT_PAGE_SIZE (${cap}) or Load more will 422`,
  )
  assert.ok(audit > 0, `PAGE_SIZES.audit (${audit}) must be positive`)
  assert.ok(
    audit <= auditCap,
    `PAGE_SIZES.audit (${audit}) must not exceed PAGE_SIZES.auditCap (${auditCap})`,
  )
})

test('Dashboard Load more clamps with Math.min(...auditCap, l + audit) and disables at the cap (issue #107)', async () => {
  const src = await readSource(DASHBOARD_PATH)

  assert.match(
    src,
    /useState[^\n(]*\(PAGE_SIZES\.audit\)/,
    'the AuditSection limit state must start at PAGE_SIZES.audit (the 100-row step)',
  )
  assert.match(
    src,
    /setLimit\(\s*\(\s*\w+\s*\)\s*=>\s*Math\.min\(\s*PAGE_SIZES\.auditCap\s*,\s*\w+\s*\+\s*PAGE_SIZES\.audit\s*\)\s*\)/,
    "the Load-more onClick must clamp the next limit with Math.min(PAGE_SIZES.auditCap, l + PAGE_SIZES.audit) so the request never exceeds the backend cap",
  )
  assert.match(
    src,
    /disabled=\{\s*\w+\s*>=\s*PAGE_SIZES\.auditCap\s*\}/,
    'the Load-more button must disable once the limit reaches PAGE_SIZES.auditCap (further clicks only refetch the same window)',
  )
})

test('no admin audit fetch hardcodes a limit beyond the backend cap (issue #107)', async () => {
  const { auditCap } = await parsePageSizes()
  const offenders = []
  for (const [name, path] of [
    ['Dashboard.tsx', DASHBOARD_PATH],
    ['Malpractice.tsx', MALPRACTICE_PATH],
  ]) {
    const src = await readSource(path)
    for (const m of src.matchAll(/\/v1\/admin\/audit\?limit=(\d+)/g)) {
      const limit = Number(m[1])
      if (limit > auditCap) {
        offenders.push(`${name}:${lineOf(src, m.index)} requests /v1/admin/audit?limit=${limit} > cap ${auditCap}`)
      }
    }
  }
  assert.equal(
    offenders.length,
    0,
    `issue #107: literal audit page sizes must stay within the backend cap (${auditCap}):\n  ${offenders.join('\n  ')}`,
  )
})

test('pure recurrence: clicking Load more from PAGE_SIZES.audit never exceeds the cap (issue #107)', async () => {
  const { audit, auditCap } = await parsePageSizes()
  // limit(n+1) = Math.min(auditCap, n + audit) — the Dashboard's onClick body.
  const nextLimit = (n) => Math.min(auditCap, n + audit)

  // Exhaustive sweep over every reachable limit value.
  for (let n = audit; n <= auditCap; n++) {
    const next = nextLimit(n)
    assert.ok(next <= auditCap, `limit(${n}) = ${next} exceeds the backend cap ${auditCap}`)
    assert.ok(next >= n, `the recurrence must not shrink the view: limit(${n}) = ${next}`)
    assert.ok(Number.isInteger(next), `limit(${n}) = ${next} must stay an integer row count`)
  }

  // Simulate the actual button: start at the initial page size and click
  // while the control is enabled (disabled at limit >= cap). Every
  // intermediate value must stay within the cap, the view must grow on every
  // click, and the clamp must land exactly on the cap.
  let limit = audit
  let clicks = 0
  while (limit < auditCap) {
    clicks++
    assert.ok(clicks <= auditCap, 'Load more must reach the cap in a bounded number of clicks (runaway recurrence)')
    const before = limit
    limit = nextLimit(limit)
    assert.ok(limit > before, `click ${clicks} must grow the view (${before} -> ${limit})`)
    assert.ok(limit <= auditCap, `after click ${clicks}, limit=${limit} exceeds the backend cap ${auditCap}`)
  }
  assert.equal(limit, auditCap, 'the clamp must land exactly on the backend cap')
})
