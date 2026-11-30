// Fixed language allowlist for the participant editor (v3.6 section 5.1).
//
// Language packages load through DIRECT dynamic imports from this module —
// no eager language barrel, no CDN, no source maps, no telemetry. Each entry
// is a tiny loader function so the bundler emits one lazy chunk per language
// and the editor route bundle stays lean. Anything not in the allowlist
// renders as plain text.

import type { LanguageSupport } from '@codemirror/language'

export type LanguageLoader = () => Promise<LanguageSupport | null>

/**
 * The allowlist. Adding a language later means adding exactly one entry here
 * (plus its pinned npm package) — no other file changes.
 */
const LANGUAGE_ALLOWLIST: Record<string, LanguageLoader> = {
  javascript: async () => {
    const mod = await import('@codemirror/lang-javascript')
    return mod.javascript()
  },
  jsx: async () => {
    const mod = await import('@codemirror/lang-javascript')
    return mod.javascript({ jsx: true })
  },
}

export function isAllowedLanguage(languageId: string): boolean {
  return languageId in LANGUAGE_ALLOWLIST
}

export function allowedLanguageIds(): string[] {
  return Object.keys(LANGUAGE_ALLOWLIST)
}

/** Load one language from the allowlist; unknown ids resolve to null (plain text). */
export async function loadEditorLanguage(languageId: string | null | undefined): Promise<LanguageSupport | null> {
  if (!languageId) return null
  const loader = LANGUAGE_ALLOWLIST[languageId]
  if (!loader) return null
  try {
    return await loader()
  } catch {
    // A failed language chunk must not break the editor: plain text fallback.
    return null
  }
}

/** Map a normalized file path to an allowlist language id (or null). */
export function languageForPath(path: string): string | null {
  const lower = path.toLowerCase()
  if (lower.endsWith('.js') || lower.endsWith('.mjs') || lower.endsWith('.cjs')) return 'javascript'
  if (lower.endsWith('.jsx')) return 'jsx'
  if (lower.endsWith('.ts') || lower.endsWith('.tsx')) return 'javascript'
  if (lower.endsWith('.json')) return 'javascript'
  return null
}
