// Incident status transition matrix, deliberately narrower than the
// server-side enforcement in backend/app/routers/admin_malpractice.py
// (STATUS_TRANSITIONS): the server also accepts identity/self transitions
// (e.g. new -> new) that the UI never offers. The UI disables buttons for
// illegal transitions; the API remains the enforcement point, so a stale
// client can never complete a transition the server would reject with
// VALIDATION_ERROR.

export const INCIDENT_STATUSES = ['new', 'under_review', 'confirmed', 'dismissed', 'action_taken'] as const
export type IncidentStatus = (typeof INCIDENT_STATUSES)[number]

export const INCIDENT_SEVERITIES = ['low', 'medium', 'high', 'critical'] as const
export type IncidentSeverity = (typeof INCIDENT_SEVERITIES)[number]

export const STATUS_TRANSITIONS: Record<IncidentStatus, IncidentStatus[]> = {
  new: ['under_review', 'dismissed'],
  under_review: ['confirmed', 'dismissed'],
  confirmed: ['under_review', 'dismissed'],
  dismissed: ['under_review'],
  action_taken: [],
}

export function canTransition(from: IncidentStatus, to: IncidentStatus): boolean {
  return STATUS_TRANSITIONS[from]?.includes(to) ?? false
}

export function isIncidentStatus(value: string): value is IncidentStatus {
  return (INCIDENT_STATUSES as readonly string[]).includes(value)
}

export function isIncidentSeverity(value: string): value is IncidentSeverity {
  return (INCIDENT_SEVERITIES as readonly string[]).includes(value)
}
