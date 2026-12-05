# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and some Oxlint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## Two build artifacts (REM-002 Wave 4)

The SPA is split into TWO entries. The import graph is the boundary: the
public participant artifact must never contain admin/reviewer code (no lazy
chunks; spec REM-002 section 4.8).

| | Participant app | Staff app |
|---|---|---|
| HTML entry | `index.html` | `admin.html` |
| Bootstrap | `src/main.tsx` | `src/staff-main.tsx` |
| Router | `src/App.tsx` on this slice (combined; the participant extraction renames it to `src/ParticipantApp.tsx`: public, auth, levels/workspace, submissions, results, leaderboard, account) | `src/StaffApp.tsx` (review console, admin console incl. ground-truth bugs/flags, staff sign-in) |
| Vite config | `vite.config.ts` | `vite.config.staff.ts` |
| Output | `dist/` on this slice (the participant extraction moves it to `dist/participant`, sourcemaps OFF) | `dist/staff` (sourcemaps ON) |
| Dev server | `npm run dev` (5173) | `npm run dev:staff` (5174; ALL /v1 proxied to the staff API on :8101) |

> Split-order notes (review-audit round 1):
> - The `dist/participant` output name, the ParticipantApp rename and the
>   staff-family dev proxy (:8101 families on 5173) arrive with the
>   participant-extraction slice; until then the participant build emits the
>   combined artifact to `dist/`.
> - `npm run dev:staff` proxies to the staff API on :8101, which the backend
>   process split (slice 4) starts - on this slice alone nothing listens on
>   :8101 yet.
> - `src/pages/admin/Challenges.tsx` calls
>   `GET /v1/admin/events/{id}/assignment`, an endpoint the backend process
>   split (slice 4) adds; merged before that slice, the assignment panel 404s
>   against main's backend (tests mock fetch, so CI stays green).
> - The artifact scan `scripts/check_participant_bundle.sh` lands with the
>   artifact-gates slice (slice 10); the marker list below documents the same
>   contract the scan will enforce.

- `npm run build` builds BOTH artifacts (`build:participant`, `build:staff`).
  `tsc -b` typechecks both entries (both live under `src/`, and both vite
  configs are covered by `tsconfig.node.json`).
- Deploy `dist/participant` to the public origin and `dist/staff` to the
  admin origin only (Cloudflare Access / gateway). The participant build
  must keep `sourcemap: false`.
- `scripts/check_participant_bundle.sh` (run by CI after the build) fails if
  `dist/participant` contains staff markers (`pages/admin`, `pages/review`,
  `AdminShell`, `GroundTruth`, `ground-truth`, `/v1/review`, `/v1/admin`
  unless allowlisted in that script, staff entry references, or any source
  map). Run `bash scripts/check_participant_bundle.sh --self-test` to verify
  the scanner itself.
- Shared chrome lives in `src/components/chrome.tsx` and carries
  PARTICIPANT-ONLY navigation; the reviewer nav is in `src/staff/chrome.tsx`
  and the admin sidebar in `src/admin/AdminShell.tsx` (staff-only graphs).
  Never add a staff route/label to the shared chrome.

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the Oxlint configuration

If you are developing a production application, we recommend enabling type-aware lint rules by installing `oxlint-tsgolint` and editing `.oxlintrc.json`:

```json
{
  "$schema": "./node_modules/oxlint/configuration_schema.json",
  "plugins": ["react", "typescript", "oxc"],
  "options": {
    "typeAware": true
  },
  "rules": {
    "react/rules-of-hooks": "error",
    "react/only-export-components": ["warn", { "allowConstantExport": true }]
  }
}
```

See the [Oxlint rules documentation](https://oxc.rs/docs/guide/usage/linter/rules) for the full list of rules and categories.

## Arena demo flag (VITE_ARENA_DEMO)

The participant arena under `src/arena/` is a self-contained prototype backed by sample
data. `DEMO_MODE` (src/arena/config.ts) is driven by the `VITE_ARENA_DEMO` build flag
and FAILS CLOSED - the demo is off unless it is explicitly enabled:

- Flag unset: the demo arena stays OFF in every build mode. No build path that
  misses the dotenv files (a custom `--mode`, a Docker stage that strips
  dotfiles, a CI runner with a different working dir) can ship the prototype
  to real participants by accident.
- Development (`npm run dev`): `.env.development` sets `VITE_ARENA_DEMO=true`,
  so the `/arena/*` route is mounted and contributors see the prototype
  without any setup.
- Production builds (`npm run build`): `.env.production` sets
  `VITE_ARENA_DEMO=false`, so the route is never mounted, the landing-page
  demo CTA disappears, and real participants get the server-driven Dashboard.
  To publish the prototype deliberately, set `VITE_ARENA_DEMO=true` in the
  build environment (process env overrides .env files).
