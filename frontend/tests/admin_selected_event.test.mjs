// Issue #106 regression: every admin page must read the selected event from
// the shared SelectedEvent context (frontend/src/admin/SelectedEvent.tsx,
// useSelectedEvent) instead of keeping a page-local events query whose
// eventId defaults through a blind events[0] fallback or the
// pickDefaultEvent effect. Overview.tsx and Infrastructure.tsx are the
// reference adopters the pattern was taken from.
//
// Like the source pins in tests/render/*.test.mjs, these assertions read the
// page sources directly (fs + regex, no build step, no extra dependencies).
// Assertions target call/import SHAPES, not bare strings: pages may
// legitimately mention `pickDefaultEvent` or `events[0]` inside comments
// explaining the migration (Dashboard.tsx does).

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const ADMIN_PAGE_DIR = fileURLToPath(new URL('../src/pages/admin/', import.meta.url))

// The nine pages named by issue #106 (Overview/Infrastructure adopted earlier).
const PAGES = [
  'Setup.tsx',
  'GroundTruthBugs.tsx',
  'GroundTruthFlags.tsx',
  'Participants.tsx',
  'Dashboard.tsx',
  'Malpractice.tsx',
  'Scoreboard.tsx',
  'Evaluations.tsx',
  'Challenges.tsx',
]

// The pages must import the shared hook from the context module (relative to
// src/pages/admin/). Multi-name imports are fine.
const CONTEXT_IMPORT_RE =
  /import\s*\{[^}]*\buseSelectedEvent\b[^}]*\}\s*from\s*['"]\.\.\/\.\.\/admin\/SelectedEvent['"]/

// Old pattern: the page-level defaulting helper imported from admin/helpers.
const HELPERS_IMPORT_RE = /import\s*\{([^}]*)\}\s*from\s*['"]\.\.\/\.\.\/admin\/helpers['"]/g

// Old pattern: a remaining call to the defaulting helper. Call shape only —
// post-migration comments legitimately mention the bare name without parens.
const PICK_CALL_RE = /\bpickDefaultEvent\s*\(/g

// Old pattern: the blind first-event fallback, e.g.
// `setEventId(eventsQ.data.events[0].id)`. Anchored on the setEventId call so
// a bare `events[0]` in a comment (Dashboard.tsx has one) cannot match.
const EVENTS0_FALLBACK_RE = /setEventId\s*\([^)\n]*\bevents\[0\]/g

function lineOf(src, index) {
  return src.slice(0, index).split('\n').length
}

function readPage(file) {
  return readFile(`${ADMIN_PAGE_DIR}${file}`, 'utf8')
}

test('every admin page imports useSelectedEvent from ../../admin/SelectedEvent (issue #106)', async () => {
  // Regex canary: the reference adopter must still match, otherwise the
  // positive assertion below would be green while testing nothing.
  const overview = await readPage('Overview.tsx')
  assert.match(
    overview,
    CONTEXT_IMPORT_RE,
    "sanity check failed: reference adopter Overview.tsx no longer matches the expected useSelectedEvent import — this test's pattern needs updating, not the pages",
  )

  const missing = []
  for (const file of PAGES) {
    const src = await readPage(file)
    if (!CONTEXT_IMPORT_RE.test(src)) missing.push(file)
  }
  assert.equal(
    missing.length,
    0,
    `issue #106: these admin pages do not import useSelectedEvent from '../../admin/SelectedEvent' — ` +
      `they must read the selected event from the shared context instead of a local events query:\n  ` +
      `${missing.join('\n  ')}`,
  )
})

test('no admin page imports pickDefaultEvent from admin/helpers anymore (issue #106)', async () => {
  const offenders = []
  for (const file of PAGES) {
    const src = await readPage(file)
    for (const m of src.matchAll(HELPERS_IMPORT_RE)) {
      const names = m[1]
        .split(',')
        .map((name) => name.trim().split(/\s+as\s+/)[0])
        .filter(Boolean)
      if (names.includes('pickDefaultEvent')) {
        offenders.push(`${file}:${lineOf(src, m.index)} imports pickDefaultEvent from '../../admin/helpers'`)
      }
    }
  }
  assert.equal(
    offenders.length,
    0,
    `issue #106: pickDefaultEvent must be gone from page imports — defaulting (persisted -> live -> newest) ` +
      `is the SelectedEventProvider's job now:\n  ${offenders.join('\n  ')}`,
  )
})

test('no admin page still calls pickDefaultEvent (the page-level defaulting effect is gone)', async () => {
  const offenders = []
  for (const file of PAGES) {
    const src = await readPage(file)
    for (const m of src.matchAll(PICK_CALL_RE)) {
      offenders.push(`${file}:${lineOf(src, m.index)} still calls pickDefaultEvent(...)`)
    }
  }
  assert.equal(
    offenders.length,
    0,
    `issue #106: pickDefaultEvent(...) call sites must be removed from the admin pages — ` +
      `the shared context resolves the default event (mentions inside comments are fine):\n  ` +
      `${offenders.join('\n  ')}`,
  )
})

test('no admin page defaults the event with a blind events[0] fallback (issue #106)', async () => {
  const offenders = []
  for (const file of PAGES) {
    const src = await readPage(file)
    for (const m of src.matchAll(EVENTS0_FALLBACK_RE)) {
      offenders.push(
        `${file}:${lineOf(src, m.index)} still falls back to the first event via setEventId(...events[0]...)`,
      )
    }
  }
  assert.equal(
    offenders.length,
    0,
    `issue #106: the local events[0] defaulting fallback (e.g. setEventId(eventsQ.data.events[0].id)) ` +
      `must be removed from the admin pages — the SelectedEventProvider owns the default now:\n  ` +
      `${offenders.join('\n  ')}`,
  )
})


test('admin pages do not own a duplicate events-list query or GET', async () => {
  const files = (await readdir(ADMIN_PAGE_DIR)).filter((file) => file.endsWith('.tsx'))
  const duplicateQueries = []
  const directListGets = []
  const queryKeyRe = /useQuery\s*\(\s*\{\s*queryKey\s*:\s*\[\s*['"]admin-events['"]/
  const listGetRe = /useQuery\s*\(\s*\{\s*queryKey\s*:\s*\[\s*['"]admin-events['"][\s\S]{0,500}?queryFn\s*:\s*\(\)\s*=>\s*api(?:<[^>]+>)?\(\s*['"]\/v1\/admin\/events\?/


  for (const file of files) {
    const src = await readPage(file)
    if (queryKeyRe.test(src)) duplicateQueries.push(file)
    if (listGetRe.test(src)) directListGets.push(file)
  }

  assert.deepEqual(duplicateQueries, [], `admin pages must not declare duplicate ['admin-events'] query keys: ${duplicateQueries.join(', ')}`)
  assert.deepEqual(directListGets, [], `admin pages must not fetch the events list directly: ${directListGets.join(', ')}`)
})

 
test('Infrastructure does not show its no-event empty state while events are loading', async () => {
  const src = await readPage('Infrastructure.tsx')
  assert.ok(src.includes('isLoading: eventsLoading'), 'Infrastructure reads the shared provider loading state')
  assert.ok(
    src.includes('!eventId && !eventsLoading && !eventsError'),
    'the no-event state is gated on a completed, successful events request',
  )
  assert.ok(src.includes('No event exists yet.'), 'the empty-state message remains available after a successful empty response')
})
