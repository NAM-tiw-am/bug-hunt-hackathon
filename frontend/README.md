# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and some Oxlint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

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
