// Render tests for the structured side-quest editor (ADM-GAP-06D,
// frontend/src/pages/admin/SidequestEditor.tsx). Pins the query contract the
// component must keep against the /v1/admin/events/{id}/sidequest family
// (revisions list, per-revision authoring fetch, audience preview), the
// revision table with status/live markers, the read-only surface for roles
// that cannot author, and the preview slicing: the participant preview never
// carries the reviewer rubric, and the reviewer preview does.
//
// SSR tier: prefetch is test-owned; the query-contract test below pins the
// component's real queryFn (exact queryKey literals and request-URL
// fragments read from the page source) so key/URL drift fails this suite
// (PDF-MAJ-4). Real fetching and mutation flows are client-tier work.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { startHarness, mockFetch, renderWithQueries, hasText, assertQueryContract, assert } from './harness.mjs'

const EVENT_ID = '11111111-1111-4111-8111-111111111111'

const PAGE_SRC = fileURLToPath(new URL('../../src/pages/admin/SidequestEditor.tsx', import.meta.url))

function revisionsPayload() {
  return {
    event_id: EVENT_ID,
    stage_id: 'st-l3',
    live_version: 1,
    revisions: [
      {
        id: 'rev-1',
        version_no: 1,
        status: 'published',
        source: 'authored',
        reason: 'freeze the side quest revision',
        content_fingerprint: 'sha256:abc',
        created_at: '2026-12-04T09:00:00Z',
        published_at: '2026-12-04T09:05:00Z',
        frozen_at: '2026-12-04T09:05:00Z',
      },
      {
        id: 'rev-2',
        version_no: 2,
        status: 'draft',
        source: 'authored',
        reason: 'edit the side quest draft',
        content_fingerprint: 'sha256:def',
        created_at: '2026-12-04T10:00:00Z',
        published_at: null,
        frozen_at: null,
      },
    ],
  }
}

function draftContent() {
  return {
    schema_version: 1,
    title: 'Side Quest: The Silent Stale Cache',
    participant_instructions: 'Find the stale-cache defect and document it.',
    objective: 'Locate the cache invalidation defect.',
    allowed_files: ['src/cache.js'],
    deliverables: ['A walkthrough note'],
    deadline_mode: 'level_window',
    explicit_deadline: null,
    max_points: '100.00',
    evaluation_mode: 'manual_review',
    scope: 'team',
    eligibility: 'All teams at Level 3.',
    max_submissions: 2,
    late_policy: 'not_accepted',
    review_states: ['submitted', 'in_review', 'decided'],
    appeal_handling: 'File a dispute within 15 minutes of release.',
    rubric: [{ criterion: 'Correct root cause', guidance: 'Names the real invalidation gap.' }],
    rubric_notes: 'Partial notes that name the file earn half.',
  }
}

function previewPayload(audience) {
  const content = draftContent()
  const preview =
    audience === 'reviewer'
      ? { ...content, status: 'draft', version_no: 2 }
      : {
          title: content.title,
          participant_instructions: content.participant_instructions,
          objective: content.objective,
          allowed_files: content.allowed_files,
          deliverables: content.deliverables,
          deadline_mode: content.deadline_mode,
          explicit_deadline: null,
          max_points: content.max_points,
          evaluation_mode: content.evaluation_mode,
          scope: content.scope,
          eligibility: content.eligibility,
          max_submissions: content.max_submissions,
          late_policy: content.late_policy,
          appeal_handling: content.appeal_handling,
          status: 'draft',
          version_no: 2,
        }
  return { audience, preview }
}

/** The three GET routes the section reads, with the literal query keys. */
const QUERY_CONTRACT = [
  { key: "['admin-sidequest-revisions', eventId]", url: '/sidequest/revisions' },
  { key: "['admin-sidequest-revision', eventId,", url: '/sidequest/revisions/${openDraft!.version_no}' },
  { key: "['admin-sidequest-preview', eventId,", url: '/preview?audience=' },
]

test('the editor keeps its query contract against the sidequest API family', async () => {
  const src = await readFile(PAGE_SRC, 'utf8')
  assertQueryContract(src, QUERY_CONTRACT, 'SidequestEditor')
})

function sectionRoutes({ revisions = revisionsPayload(), draft = null, preview = null } = {}) {
  const routes = [{ match: `/v1/admin/events/${EVENT_ID}/sidequest/revisions`, body: revisions }]
  if (draft) routes.push({ match: `/v1/admin/events/${EVENT_ID}/sidequest/revisions/2`, body: draft })
  if (preview) {
    routes.push({
      match: `/v1/admin/events/${EVENT_ID}/sidequest/revisions/2/preview?audience=${preview.audience}`,
      body: preview,
    })
  }
  return routes
}

function sectionQueries({ draft = false, preview = null } = {}) {
  const queries = [
    { key: ['admin-sidequest-revisions', EVENT_ID], path: `/v1/admin/events/${EVENT_ID}/sidequest/revisions` },
  ]
  if (draft) {
    queries.push({ key: ['admin-sidequest-revision', EVENT_ID, 2], path: `/v1/admin/events/${EVENT_ID}/sidequest/revisions/2` })
  }
  if (preview) {
    queries.push({
      key: ['admin-sidequest-preview', EVENT_ID, 2, preview.audience],
      path: `/v1/admin/events/${EVENT_ID}/sidequest/revisions/2/preview?audience=${preview.audience}`,
    })
  }
  return queries
}

test('renders the revision table with statuses and the live marker', async () => {
  const { load, stop } = await startHarness()
  try {
    const { SidequestSection } = await load('/src/pages/admin/SidequestEditor.tsx')
    mockFetch(sectionRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(SidequestSection, { eventId: EVENT_ID, role: 'organizer' }),
      queries: sectionQueries(),
    })
    assert.ok(hasText(html, 'Side quest (Level 3)'), 'the section renders')
    assert.ok(hasText(html, 'Live revision:'), 'the live version marker renders')
    assert.ok(hasText(html, 'freeze the side quest revision'), 'the published revision reason renders')
    assert.ok(hasText(html, 'draft v2'), 'the open draft chip renders')
    assert.ok(hasText(html, 'Save draft'), 'the authoring form is present for an organizer')
  } finally {
    stop()
  }
})

test('an organizer with no open draft sees the create affordance and no publish', async () => {
  const { load, stop } = await startHarness()
  try {
    const { SidequestSection } = await load('/src/pages/admin/SidequestEditor.tsx')
    const empty = { event_id: EVENT_ID, stage_id: 'st-l3', live_version: null, revisions: [] }
    mockFetch(sectionRoutes({ revisions: empty }))
    const { html } = await renderWithQueries({
      load,
      element: createElement(SidequestSection, { eventId: EVENT_ID, role: 'organizer' }),
      queries: sectionQueries(),
    })
    assert.ok(hasText(html, 'New draft revision'), 'the create control renders without an open draft')
    assert.ok(!hasText(html, 'Publish revision'), 'publish is hidden without an open draft')
    // F-03 (audit): the unelevated initial state must offer the elevation
    // control up front. The old gating rendered the step-up panel only after
    // an action had already failed with ADMIN_STEP_UP_REQUIRED, while every
    // authoring button stays disabled until elevated — a circular gate with
    // no entry point.
    assert.ok(html.includes('Step-up confirmation'), 'the step-up panel renders up front for an authoring role, not only after a failed action')
    assert.ok(hasText(html, 'Confirm identity for privileged operations'), 'the elevation banner renders in the unelevated state')
  } finally {
    stop()
  }
})

test('a non-authoring role sees the read-only surface without action controls', async () => {
  const { load, stop } = await startHarness()
  try {
    const { SidequestSection } = await load('/src/pages/admin/SidequestEditor.tsx')
    mockFetch(sectionRoutes())
    const { html } = await renderWithQueries({
      load,
      element: createElement(SidequestSection, { eventId: EVENT_ID, role: 'reviewer' }),
      queries: sectionQueries(),
    })
    assert.ok(hasText(html, 'Read only'), 'the read-only state renders')
    assert.ok(!hasText(html, 'Save draft'), 'no authoring controls for a non-authoring role')
    assert.ok(!hasText(html, 'New draft revision'), 'no create control for a non-authoring role')
    assert.ok(!html.includes('Step-up confirmation'), 'no elevation control for a non-authoring role')
  } finally {
    stop()
  }
})

test('the participant preview carries no reviewer rubric; the reviewer preview does', async () => {
  const { load, stop } = await startHarness()
  try {
    const { ParticipantPreview, ReviewerPreview } = await load('/src/pages/admin/SidequestEditor.tsx')
    const participant = renderToString(createElement(ParticipantPreview, { preview: previewPayload('participant').preview }))
    assert.ok(hasText(participant, 'Instructions'), 'the participant labels render')
    assert.ok(hasText(participant, 'Find the stale-cache defect and document it.'), 'the instructions render')
    assert.ok(
      !hasText(participant, 'Names the real invalidation gap.'),
      'the reviewer guidance never renders in the participant slice',
    )
    assert.ok(!hasText(participant, 'in_review'), 'review states stay out of the participant slice')

    const reviewer = renderToString(createElement(ReviewerPreview, { preview: previewPayload('reviewer').preview }))
    assert.ok(
      hasText(reviewer, 'Names the real invalidation gap.'),
      'the reviewer guidance renders in the reviewer preview',
    )
    assert.ok(hasText(reviewer, 'in_review'), 'the review states render for the reviewer')
  } finally {
    stop()
  }
})

test('no event selected renders the empty state', async () => {
  const { load, stop } = await startHarness()
  try {
    const { SidequestSection } = await load('/src/pages/admin/SidequestEditor.tsx')
    // the section's queries run before the early return, so render through
    // the provider wrapper like the other suites
    const { html } = await renderWithQueries({
      load,
      element: createElement(SidequestSection, { eventId: '', role: 'organizer' }),
      queries: [],
    })
    assert.ok(hasText(html, 'Select an event'), 'the empty state renders without an event id')
  } finally {
    stop()
  }
})
