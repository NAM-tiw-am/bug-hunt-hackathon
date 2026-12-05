# FRONTEND_DOCTRINE.md

Status: active (updated 2026-12-04). Governing engineering and visual doctrine for `frontend/` in Bug Hunt CTF (Fall Back). Supersedes the retired obsidian/bone/volt token values in `docs/FRONTEND_DESIGN_DIRECTION.md` while preserving the core "Case File" structural discipline.

## 1. Visual Concept: Sci-Fi Case File (Pinkish-Black Obsidian)

Fall Back is a full-stack debugging investigation framed as a high-precision technical dossier. The interface pairs structural case-file rigor (ruled 1px hairlines, exhibit stamps, tabular monospace receipts, sharp corners) with a nocturnal sci-fi palette anchored in pinkish-black obsidian, rose-pink active signals, deep ultraviolet structure, and restrained champagne-gold instrumentation accents.

Core visual rules:

- Depth comes from surface stepping and 1px hairline borders only. No box-shadow drop shadows, no blurry neon glows, no frosted glassmorphism, and no gradient washes across cards.
- Corner radius is capped at `3px` (`--radius: 3px`, `--radius-sm: 2px`) to maintain crisp architectural edges.
- Color follows a 60-30-10 budget: 60% pinkish-black obsidian canvas (`--ink`), 30% dark rose-plum structural panels and borders (`--panel`, `--panel-2`, `--line`, `--line-strong`), and 10% accent budget split cleanly across rose-pink (`--signal`), ultraviolet (`--purple`), and muted champagne-gold (`--gold`).
- Never convey semantic status by color alone. Every chip, badge, timer phase, and verdict pairs color with explicit monospace text or icon affordance.

## 2. Authoritative Design Tokens (`frontend/src/styles/tokens.css`)

| Token | Hex / Value | Role |
| --- | --- | --- |
| `--ink` | `#08060a` | Primary page canvas (deep pinkish-black obsidian) |
| `--panel` | `#110c14` | Primary raised container and sidebar background |
| `--panel-2` | `#19111d` | Secondary surface, table headers, input backgrounds |
| `--line` | `#322038` | Default 1px hairline dividers and panel borders |
| `--line-strong` | `#53335c` | Emphasized structural borders, chip outlines, datum lines |
| `--paper` | `#f4ecf2` | Primary prose and headings (starlight rose-alabaster) |
| `--muted` | `#b098ae` | Secondary labels, timestamps, muted metadata |
| `--signal` | `#eb5293` | Active navigation, focus rings, link hover, primary border accent |
| `--signal-dim` | `#c73875` | Dimmed signal step |
| `--signal-soft` | `rgba(235, 82, 147, 0.11)` | Highlighted code line and subtle selection tint |
| `--signal-soft-strong` | `rgba(235, 82, 147, 0.21)` | Selected line range and CodeMirror match highlight |
| `--pink` | `#eb5293` | Hero pennant upper trim, telemetry accents, scorebar legend |
| `--pink-deep` | `#9c1b52` | Primary CTA fill (`Enter Competition`) and dominant score segment |
| `--pink-deep-hover` | `#b82262` | Primary CTA hover fill |
| `--purple` | `#9b6dff` | Mast core, targeting reticle frame, crosshairs, secondary accents |
| `--purple-deep` | `#4e2b9e` | Mid-tier score bar segment (`Code review 30%`) |
| `--gold` | `#d4ad54` | Restrained champagne-gold highlights (meta separators, finial core, lower flag trim, 20% score text) |
| `--ok` | `#4ade9a` | Verified / released / healthy semantic status |
| `--warn` | `#d4ad54` | Paused / warning / approaching deadline semantic status |
| `--danger` | `#ff4d7d` | Rejected / destructive / critical alert semantic status |
| `--info` | `#b18cff` | Sealed / in-review / informational semantic status |

Rule on hardcoding: component stylesheets (`app.css`, `admin.css`, `editor.css`, `editable.css`, `flagpanel.css`) must reference tokens from `tokens.css` rather than one-off hex colors.

## 3. Typography & Copy Discipline

- **Display headings**: `Fraunces` (self-hosted `@fontsource/fraunces`), weights 400, 600, 700.
- **UI & body copy**: `Archivo` (self-hosted `@fontsource/archivo`), weights 400, 500, 600.
- **Code, telemetry, receipts, and chips**: `IBM Plex Mono` (self-hosted `@fontsource/ibm-plex-mono`), weights 400, 500, 600. Always apply `font-variant-numeric: tabular-nums` on timers, scores, and metric tables.
- **Banned typography**: Do not introduce `Inter`, `Geist`, `Space Grotesk`, or `Roboto`. Do not use em dashes (`U+2014`) in any UI copy or documentation.
- **Safe rendering**: Never render participant-supplied or challenge-supplied strings via `dangerouslySetInnerHTML`. Use plain text nodes or `PlainMarkdown`.

## 4. Flag Monument & Physics Motion Architecture

The landing hero flag (`FlagIllustration` in `frontend/src/pages/Landing.tsx`) is an interactive vector engineering standard rather than a static or keyframed clip-art graphic:

- **Cloth Physics Solver**: A `19 x 7` Verlet particle grid (`133` nodes) with horizontal, vertical, diagonal shear, and skip-one bending constraints solved over `7` relaxation iterations per `requestAnimationFrame` tick. Column `0` stays pinned along the hoist spine (`x = 110`).
- **Aerodynamic Forces**: Combines steady horizontal wind tension, subtle downward fabric weight, three non-harmonic traveling wave terms propagating from hoist (`u = 0`) to swallowtail tips (`u = 1`), periodic gust envelopes, and cursor pointer wind impulses on hover.
- **Zero React Re-Renders**: All frame updates mutate SVG DOM `ref` attributes directly (`clothRef`, `clipClothRef`, `weaveRef`, `topTrimRef`, `bottomTrimRef`, `foldGroupRef`, `emblemRef`) without triggering React state reconciliation.
- **3D Fold Shading & Coupled Emblem**: Vertical surface-slope bands clipped to the live swallowtail boundary render dark fold creases (`#040207`) and ambient violet/pink wave crests (`#6c42b8` / `#eb5293`). The center `</>` targeting shield translates, rotates, and horizontally foreshortens directly from the live mid-cloth nodes.
- **Reduced Motion Compliance**: Under `prefers-reduced-motion: reduce`, the solver runs `65` warm-up steps offline to settle into a realistic draped pose once and skips scheduling `requestAnimationFrame`.
- **Bidirectional Scroll Fade**: Public-route sections across Landing, Event Details, Rules, Privacy, Terms, and the site footer smoothly fade and settle in when scrolling into view from the bottom (`--scroll-vis`, `--scroll-shift`, `--scroll-scale`) and fade cleanly out when scrolling out toward the sticky top header (`useScrollReveal` in `frontend/src/lib/useScrollReveal.ts` mounted via `PublicLayout`), with `:focus-within` and `prefers-reduced-motion` overrides ensuring full accessibility.
- **Brand Continuity**: `FlagIcon` (`frontend/src/ui/icons.tsx`) and `frontend/public/favicon.svg` share the notched swallowtail silhouette, faceted diamond finial, mast base, and pinkish-black / violet / gold palette.

## 5. Forbidden Patterns (Anti-Slop Guardrails)

- No purple-gradient cards, radial background orbs, blurred neon shadows, or glossy pill capsules.
- No fake status tickers (`"LATENCY: 12ms"`), hallucinated score gauges, or decorative pulsing green dots on static labels.
- No third-party icon libraries (Lucide, FontAwesome, Heroicons) or emoji in UI chrome. Extend `frontend/src/ui/icons.tsx` using clean `24x24` `1.5px` square-cap stroke SVG primitives.
- No symmetrical three-card SaaS feature triads or cards nested inside bordered cards.
- No client-side secrets, ground-truth manifests (`organizer/`), or client-authoritative timers or scores.

## 6. Architecture & Backend Separation

- `frontend/` is a standalone React 19 + Vite 8 + TypeScript SPA using `@tanstack/react-query` and `react-router-dom`.
- In this runtime, `server.ts` and `server/*.ts` host the Express API (`/v1/*`, `/health`, `/readyz`), workspace WebSocket notifier (`/v1/workspaces/:id/notify`), and Vite middleware on port `3000`.
- Frontend code communicates strictly through `/v1/*` HTTP/WebSocket contracts (`frontend/src/lib/api.ts`, `frontend/src/lib/workspace-api.ts`) and never touches backend persistence, scoring logic, or restricted organizer files.

## 7. Verification Gates

Before shipping any frontend change, all three workspace checks must pass with zero errors:

1. `npm run build --workspace=frontend` (`tsc -b && vite build`)
2. `npm run lint --workspace=frontend` (`oxlint`)
3. `npm test --workspace=frontend` (`node --test`)
