# Participant console looksWant layout note

Status: active (2026-12-05). Describes the visual target for the
participant console restyle and the mapping the implementing branch
landed. Prose only: no code, no mock data. Claims about the recovered
blueprint are verified against the repository history; per-page evidence
lives in the pull request body.

## Purpose and recovery method

The participant console is fully functional but visually generic compared to
the refined VSCode-like workspace composition the project produced before
pull request 101. That composition existed in the retired demo arena, which
was removed on the v3.6 branch because it shipped fake data, a fake test
runner, and a client-authoritative countdown. The removal was correct: none
of that material may return.

The visual target ("looksWant") is recovered read-only from git history. The
arena tree is intact at the first parent of commit `be026b9` (commit
`2ae68ad`, the pre-deletion state on main). It was exported to a scratch
directory outside the repository and used purely as a visual reference for
layout regions, panel composition, spacing, and typography scale. The scratch
copy is never committed, and the `frontend/src/arena/` path is never
recreated. The change ports only the arrangement of surfaces; no arena
data, provider, service, config constant, or string returns.

## What the arena got right

The demo arena console read like a purpose-built competition tool rather than
a generic admin panel. The traits worth recovering are structural:

- A dedicated application shell: a compact top bar carrying brand, live
  status, team identity, a level chip, and the event countdown; below it a
  persistent left sidebar with primary navigation, a progression list, and a
  policy footnote; and a content region that scrolls independently.
- A clear content grammar per page: a page header with an overline, a display
  heading, and a one-line description; then panels that each carry an
  eyebrow, a title, and an optional header action; then dense, hairline-ruled
  rows and tables inside the panels.
- Compact primitives: small square stamps for status, tight mono labels, a
  tab row with an underline indicator, a two-column split for detail-plus-
  side-panel layouts, and restrained empty states.
- Responsive collapse done by region: the sidebar narrows, then hides; meta
  text in the top bar drops out before the countdown does; grids fall to one
  column.

## Mapping to the current console

The current information architecture stays exactly as it is. Arena navigation
concepts map onto existing routes as follows. Overview becomes the dashboard
at `/dashboard`. Current Level becomes the server-derived level flow entry
(the resume target the dashboard already computes from `/v1/progress`).
Challenges becomes the level flow pages under `/level/:levelNo` (explain,
rules, guide). Repository becomes the repository context surfaced on the
dashboard and the LevelKnowMore repo viewer. Code Workspace stays the level
workspace at `/level/:levelNo/run`, which keeps its own full-bleed chrome.
Flag Submissions becomes `/app/submissions`. Team becomes the team panel on
the dashboard. Leaderboard becomes `/app/leaderboard`. Account stays
`/app/account` as the shell's profile affordance.

The shell is rebuilt around `ConsoleShell` in
`frontend/src/components/chrome.tsx`: a top bar with the wordmark, a live
event chip, the signed-in identity, and a server-derived countdown; a sidebar
with the existing five-item participant navigation plus a progression list
derived from the levels query; and a scrollable content region. All data in
the shell comes from existing server queries. The countdown derives from
`useServerNow` plus the round window in `/v1/state`; it never reads
`Date.now()` bare, and it degrades to explicit waiting states (schedule
pending, paused, syncing clock) when the server facts are not in yet. The
shell subscribes to the levels, progress, team, and state queries on every
console page, so records pages now share the same polls the dashboard
already ran; the shared react-query cache keys keep this to one request
per interval, not one per surface.

## The codespace IDE composition

The level workspace at `/level/:levelNo/run` keeps its own full-bleed chrome,
and it is the one surface that needed the arena's purpose-built-tool feel most.
Its earlier arrangement was a page bar plus three panels in a wrapped grid,
which read as documents on a page rather than as an editor. It has been
rebuilt from scratch on the arena's IDE composition (visual shape only, from
the same recovered reference): a title bar carrying the exhibit number, level
title, option and state chips, the server-derived countdown and the actions;
an activity rail that toggles the regions; a primary sidebar holding the
repository explorer with a file filter and the open-editor list; an editor
group with open-file tabs (dirty markers, close buttons), a breadcrumb row
with the edited state and the diff export, and the editor surface; a
resizable, collapsible right dock (submission summary and workspace details
for editable levels, the flag report for read-only levels); a collapsible
bottom panel (build and run, my artifacts, the offline outbox); and a mono
status bar. Every value stays on the existing server queries and the
persistence, lease, autosave, outbox and submission flows are unchanged.

## Token translation

The arena stylesheet hardcoded a cool blue-grey palette (`#14191f`,
`#151a20`, `#11161b`, and similar) that predates the current doctrine. Every
ported rule is re-expressed through `frontend/src/styles/tokens.css`:
canvas `--ink`, surfaces `--panel` and `--panel-2`, hairlines `--line` and
`--line-strong`, text `--paper` and `--muted`, accents `--signal` and
friends. No one-off hex values enter `app.css`. Radius stays capped at 3px,
depth stays on borders and surface steps only, motion stays under 150ms, and
status is never conveyed by color alone (chips pair tone with text, the
countdown pairs phase with an explicit label).

## Typographic scale

The arena used a denser scale than the current console: display page
titles near 26px (the console port clamps its page titles up to 28px),
16px panel titles, 10px mono overlines, 12 to 13px body, and 9.5 to
10px table headers. The port keeps this scale but renders display headings
in Fraunces and overlines, stamps, and receipts in IBM Plex Mono per the
doctrine, with Archivo for UI copy. The 4px spacing base and the existing
section rhythm are unchanged.

## Demo-data prevention

The arena is one hundred percent mock content, so the port copies shape only.
Banned outright: any `arena/` file or path, the demo provider and context,
the demo banner, fake team identifiers, fake repository contents, fake
leaderboard rows, fake notifications, fake scores, the fake test runner and
its output strings, the client-authoritative countdown, and every hardcoded
hex from the arena stylesheet. Every value rendered by the new shell and
pages comes from an existing server query; every grep gate for demo
identifiers must stay clean before each commit.

## Verification intent

Each round of the restyle landed as a granular commit with the focused
render tests green: the shell rebuild carries
`frontend/tests/render/participant_shell.test.mjs`, the primitives carry
`participant_primitives.test.mjs`, the dashboard carries
`participant_dashboard.test.mjs`, the records pages carry
`participant_records.test.mjs`, and the level flow pages carry
`participant_levelflow.test.mjs`. The final branch runs the full gate
set: oxlint, the node test suite, both build artifacts, the function
typecheck, the participant bundle boundary scan, the staff graph route
scan, the flag and docs hygiene lints, and the backend pytest suite.
Live end-to-end verification against a running split stack is
provisionally out of scope for this change and is marked unrun in the
pull request body unless a stack was available.
