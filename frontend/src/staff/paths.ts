import type { Role } from '../lib/types'

// REM-002 PR final R3 (reviewer 4 F-7): staff console paths live ONLY in the
// staff-only import graph (this module is imported by src/pages/admin/* and
// src/staff/*, never by the participant entry). The shared lib/auth.tsx
// homePathFor will return '/' for staff roles on the public origin once the
// participant extraction lands (the participant SPA then has no /review or
// /admin routes, and the CI participant-artifact scan bans those literals in
// dist/participant); until that slice merges the combined App.tsx still
// mounts them, which is why this mapping exists here either way.
export function staffHomePathFor(role: Role): string {
  if (role === 'reviewer') return '/review'
  return '/admin'
}
