import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import { useSelectedEvent } from '../../admin/SelectedEvent'
import {
  Button,
  ConfirmButton,
  EmptyState,
  ErrorBanner,
  Field,
  LoadingShell,
  Panel,
  PlainMarkdown,
  StatusChip,
} from '../../ui/components'
import { needsStepUp, StepUpPanel, useStepUpWindow } from '../../components/StepUp'

/**
 * Structured side-quest authoring for the Level 3 stage (ADM-GAP-06D).
 * Talks to the /v1/admin/events/{id}/sidequest family: one open draft at a
 * time, participant and reviewer previews before publishing, and a publish
 * action that freezes the revision server-side and copies the participant
 * slice into the Level 3 stage config. The rubric and review states are
 * reviewer-facing only and never reach the participant payload.
 */

type RubricCriterion = { criterion: string; guidance: string }

type SidequestContent = {
  schema_version: number
  title: string
  participant_instructions: string
  objective: string
  allowed_files: string[]
  deliverables: string[]
  deadline_mode: 'level_window' | 'explicit'
  explicit_deadline: string | null
  max_points: string
  evaluation_mode: 'manual_review' | 'organizer_test_result'
  scope: 'individual' | 'team'
  eligibility: string
  max_submissions: number
  late_policy: 'not_accepted' | 'grace_window'
  review_states: string[]
  appeal_handling: string
  rubric: RubricCriterion[]
  rubric_notes: string | null
}

type RevisionRow = {
  id: string
  version_no: number
  status: 'draft' | 'published'
  source: 'authored' | 'imported'
  reason: string
  content_fingerprint: string
  created_at: string
  published_at: string | null
  frozen_at: string | null
}

type RevisionsResponse = {
  event_id: string
  stage_id: string
  live_version: number | null
  revisions: RevisionRow[]
}

type PreviewResponse = { audience: 'participant' | 'reviewer'; preview: Record<string, unknown> }

const SCHEMA_VERSION = 1

const lines = (value: string): string[] =>
  value
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0)

const listText = (items: string[]): string => items.join('\n')

/** Form -> API content; empty rubric notes collapse to null like the API model. */
function buildContent(form: FormState): SidequestContent {
  const rubric = form.rubric
    .map((row) => ({ criterion: row.criterion.trim(), guidance: row.guidance.trim() }))
    .filter((row) => row.criterion.length > 0 || row.guidance.length > 0)
  const notes = form.rubric_notes.trim()
  return {
    schema_version: SCHEMA_VERSION,
    title: form.title.trim(),
    participant_instructions: form.participant_instructions.trim(),
    objective: form.objective.trim(),
    allowed_files: lines(form.allowed_files_text),
    deliverables: lines(form.deliverables_text),
    deadline_mode: form.deadline_mode,
    explicit_deadline: form.deadline_mode === 'explicit' ? form.explicit_deadline || null : null,
    max_points: form.max_points.trim(),
    evaluation_mode: form.evaluation_mode,
    scope: form.scope,
    eligibility: form.eligibility.trim(),
    max_submissions: form.max_submissions,
    late_policy: form.late_policy,
    review_states: lines(form.review_states_text),
    appeal_handling: form.appeal_handling.trim(),
    rubric: rubric.length > 0 ? rubric : [{ criterion: '', guidance: '' }],
    rubric_notes: notes.length > 0 ? notes : null,
  }
}

type FormState = {
  title: string
  participant_instructions: string
  objective: string
  allowed_files_text: string
  deliverables_text: string
  deadline_mode: SidequestContent['deadline_mode']
  explicit_deadline: string
  max_points: string
  evaluation_mode: SidequestContent['evaluation_mode']
  scope: SidequestContent['scope']
  eligibility: string
  max_submissions: number
  late_policy: SidequestContent['late_policy']
  review_states_text: string
  appeal_handling: string
  rubric: RubricCriterion[]
  rubric_notes: string
}

const DEFAULT_FORM: FormState = {
  title: '',
  participant_instructions: '',
  objective: '',
  allowed_files_text: '',
  deliverables_text: '',
  deadline_mode: 'level_window',
  explicit_deadline: '',
  max_points: '',
  evaluation_mode: 'manual_review',
  scope: 'team',
  eligibility: '',
  max_submissions: 1,
  late_policy: 'not_accepted',
  review_states_text: 'submitted\nin_review\ndecided',
  appeal_handling: '',
  rubric: [{ criterion: '', guidance: '' }],
  rubric_notes: '',
}

function formFromContent(content: SidequestContent | null): FormState {
  if (!content) return { ...DEFAULT_FORM, rubric: [{ criterion: '', guidance: '' }] }
  return {
    title: content.title,
    participant_instructions: content.participant_instructions,
    objective: content.objective,
    allowed_files_text: listText(content.allowed_files),
    deliverables_text: listText(content.deliverables),
    deadline_mode: content.deadline_mode,
    explicit_deadline: content.explicit_deadline ?? '',
    max_points: String(content.max_points),
    evaluation_mode: content.evaluation_mode,
    scope: content.scope,
    eligibility: content.eligibility,
    max_submissions: content.max_submissions,
    late_policy: content.late_policy,
    review_states_text: listText(content.review_states),
    appeal_handling: content.appeal_handling,
    rubric: content.rubric.length > 0 ? content.rubric : [{ criterion: '', guidance: '' }],
    rubric_notes: content.rubric_notes ?? '',
  }
}

/** The participant preview renders exactly what the frozen block will ship.
 * Exported for the SSR render suite, which pins the slice contract. */
export function ParticipantPreview({ preview }: { preview: Record<string, unknown> }) {
  const text = (key: string): string => (typeof preview[key] === 'string' ? (preview[key] as string) : '')
  const items = (key: string): string[] => (Array.isArray(preview[key]) ? (preview[key] as string[]) : [])
  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <div>
        <span className="overline">Title</span>
        <div>{text('title') || '(not set)'}</div>
      </div>
      <div>
        <span className="overline">Objective</span>
        <div>{text('objective') || '(not set)'}</div>
      </div>
      <div>
        <span className="overline">Instructions</span>
        <PlainMarkdown text={text('participant_instructions') || '(not set)'} />
      </div>
      <div>
        <span className="overline">Allowed files and resources</span>
        <ul>{items('allowed_files').map((item) => <li key={item}>{item}</li>)}</ul>
      </div>
      <div>
        <span className="overline">Deliverables</span>
        <ul>{items('deliverables').map((item) => <li key={item}>{item}</li>)}</ul>
      </div>
      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
        <div>
          <span className="overline">Deadline</span>
          <div>
            {preview['deadline_mode'] === 'explicit' && text('explicit_deadline')
              ? text('explicit_deadline')
              : 'The Level 3 level window (server enforced)'}
          </div>
        </div>
        <div>
          <span className="overline">Maximum points</span>
          <div>{text('max_points') || '(not set)'}</div>
        </div>
        <div>
          <span className="overline">Scope</span>
          <div>{preview['scope'] === 'individual' ? 'Individual' : 'Team'}</div>
        </div>
        <div>
          <span className="overline">Evaluated by</span>
          <div>{preview['evaluation_mode'] === 'organizer_test_result' ? 'Recorded test results' : 'Reviewer decision'}</div>
        </div>
        <div>
          <span className="overline">Submission limit</span>
          <div>{String(preview['max_submissions'] ?? '')}</div>
        </div>
        <div>
          <span className="overline">Late submissions</span>
          <div>{preview['late_policy'] === 'grace_window' ? 'Accepted within the grace window' : 'Not accepted'}</div>
        </div>
      </div>
      <div>
        <span className="overline">Eligibility</span>
        <PlainMarkdown text={text('eligibility') || '(not set)'} />
      </div>
      <div>
        <span className="overline">Appeals</span>
        <PlainMarkdown text={text('appeal_handling') || '(not set)'} />
      </div>
    </div>
  )
}

/** The reviewer preview adds the rubric and the review states.
 * Exported for the SSR render suite, which pins the slice contract. */
export function ReviewerPreview({ preview }: { preview: Record<string, unknown> }) {
  const rubric = Array.isArray(preview['rubric']) ? (preview['rubric'] as RubricCriterion[]) : []
  const states = Array.isArray(preview['review_states']) ? (preview['review_states'] as string[]) : []
  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <div>
        <span className="overline">Review states</span>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {states.map((state) => <StatusChip key={state} value={state} />)}
        </div>
      </div>
      <div>
        <span className="overline">Rubric</span>
        <ul style={{ display: 'grid', gap: 6 }}>
          {rubric.map((row, index) => (
            <li key={`${index}-${row.criterion}`}>
              <strong>{row.criterion}</strong>
              <div className="small">{row.guidance}</div>
            </li>
          ))}
        </ul>
      </div>
      {typeof preview['rubric_notes'] === 'string' && (preview['rubric_notes'] as string).trim().length > 0 && (
        <div>
          <span className="overline">Rubric notes</span>
          <PlainMarkdown text={preview['rubric_notes'] as string} />
        </div>
      )}
    </div>
  )
}

export function SidequestSection({ eventId, role }: { eventId: string; role: string | null }) {
  const queryClient = useQueryClient()
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs } = useStepUpWindow(stepUpUntil)
  const [form, setForm] = useState<FormState>(() => formFromContent(null))
  const [formVersion, setFormVersion] = useState<number | null>(null)
  const [formFingerprint, setFormFingerprint] = useState<string | null>(null)
  const [publishReason, setPublishReason] = useState('')
  const [actionError, setActionError] = useState<unknown>(null)
  const [previewAudience, setPreviewAudience] = useState<'participant' | 'reviewer' | null>(null)

  const canAct = role === 'organizer' || role === 'admin'

  const revisionsQ = useQuery<RevisionsResponse>({
    queryKey: ['admin-sidequest-revisions', eventId],
    queryFn: () => api(`/v1/admin/events/${eventId}/sidequest/revisions`),
    enabled: eventId.length > 0,
  })

  const revisions = revisionsQ.data?.revisions ?? []
  const liveVersion = revisionsQ.data?.live_version ?? null
  const openDraft = useMemo(() => revisions.find((row) => row.status === 'draft') ?? null, [revisions])

  // Load the open draft into the form exactly once per draft version.
  const draftQ = useQuery<{ content: SidequestContent; content_fingerprint: string; status: string }>({
    queryKey: ['admin-sidequest-revision', eventId, openDraft?.version_no ?? 0],
    queryFn: () => api(`/v1/admin/events/${eventId}/sidequest/revisions/${openDraft!.version_no}`),
    enabled: eventId.length > 0 && openDraft !== null,
  })
  const [draftLoaded, setDraftLoaded] = useState<number | null>(null)
  if (draftQ.data && openDraft && draftLoaded !== openDraft.version_no) {
    setDraftLoaded(openDraft.version_no)
    setFormVersion(openDraft.version_no)
    setFormFingerprint(draftQ.data.content_fingerprint)
    setForm(formFromContent(draftQ.data.content))
  }

  const previewQ = useQuery<PreviewResponse>({
    queryKey: ['admin-sidequest-preview', eventId, formVersion ?? 0, previewAudience ?? 'participant'],
    queryFn: () =>
      api(
        `/v1/admin/events/${eventId}/sidequest/revisions/${formVersion}/preview?audience=${previewAudience}`,
      ),
    enabled: eventId.length > 0 && formVersion !== null && previewAudience !== null,
  })

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['admin-sidequest-revisions', eventId] })
    void queryClient.invalidateQueries({ queryKey: ['admin-sidequest-revision', eventId] })
    void queryClient.invalidateQueries({ queryKey: ['admin-sidequest-preview', eventId] })
  }

  const createRevision = useMutation({
    mutationFn: (content: SidequestContent) =>
      api<{ version_no: number }>(`/v1/admin/events/${eventId}/sidequest/revisions`, {
        method: 'POST',
        body: { content, reason: 'Author the Level 3 side quest in the console' },
      }),
  })
  const updateRevision = useMutation({
    mutationFn: (payload: { content: SidequestContent; fingerprint: string | null }) =>
      api<{ version_no: number }>(`/v1/admin/events/${eventId}/sidequest/revisions/${formVersion}`, {
        method: 'PUT',
        body: {
          content: payload.content,
          reason: 'Edit the Level 3 side quest draft',
          ...(payload.fingerprint ? { if_unchanged_fingerprint: payload.fingerprint } : {}),
        },
      }),
  })
  const publishRevision = useMutation({
    mutationFn: (reason: string) =>
      api<{ version_no: number; stage_content_fingerprint: string }>(
        `/v1/admin/events/${eventId}/sidequest/revisions/${formVersion}/publish`,
        { method: 'POST', body: { reason } },
      ),
  })

  const runAction = async (action: () => Promise<unknown>) => {
    setActionError(null)
    try {
      await action()
      invalidate()
    } catch (err) {
      setActionError(err)
    }
  }

  const saveDraft = () =>
    runAction(async () => {
      const content = buildContent(form)
      if (formVersion === null) {
        await createRevision.mutateAsync(content)
      } else {
        await updateRevision.mutateAsync({ content, fingerprint: formFingerprint })
      }
      setPublishReason('')
    })

  const publishDraft = () =>
    runAction(async () => {
      await publishRevision.mutateAsync(publishReason.trim())
      setPublishReason('')
    })

  if (eventId.length === 0) {
    return (
      <Panel title="Side quest (Level 3)">
        <EmptyState title="Select an event" note="Choose an event above to author its Level 3 side quest." />
      </Panel>
    )
  }

  if (revisionsQ.isError) {
    return (
      <Panel title="Side quest (Level 3)">
        <ErrorBanner error={revisionsQ.error} onRetry={() => void revisionsQ.refetch()} />
      </Panel>
    )
  }

  if (revisionsQ.isLoading) {
    return (
      <Panel title="Side quest (Level 3)">
        <LoadingShell label="Loading side quest revisions" />
      </Panel>
    )
  }

  const busy = createRevision.isPending || updateRevision.isPending || publishRevision.isPending
  const needsConfirm = needsStepUp(actionError)

  return (
    <Panel
      title="Side quest (Level 3)"
      actions={
        <>
          {liveVersion !== null && (
            <span className="muted small">
              Live revision: <strong>{liveVersion}</strong>
            </span>
          )}
          <StatusChip value={openDraft ? `draft v${openDraft.version_no}` : 'no draft'} />
        </>
      }
    >
      <div style={{ display: 'grid', gap: 16 }}>
        {revisions.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Status</th>
                  <th>Source</th>
                  <th>Reason</th>
                  <th>Created</th>
                  <th>Published</th>
                </tr>
              </thead>
              <tbody>
                {revisions.map((row) => (
                  <tr key={row.id} style={liveVersion === row.version_no ? { fontWeight: 600 } : undefined}>
                    <td>{row.version_no}</td>
                    <td><StatusChip value={row.status} /></td>
                    <td>{row.source}</td>
                    <td className="small">{row.reason}</td>
                    <td className="small">{row.created_at.slice(0, 16).replace('T', ' ')}</td>
                    <td className="small">{row.published_at ? row.published_at.slice(0, 16).replace('T', ' ') : '-'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {/* F-03 (audit): the panel used to render only after an action had
            already failed with ADMIN_STEP_UP_REQUIRED, while every authoring
            button is disabled until the session is elevated - a circular gate
            with no entry point. Offer the confirmation up front, like the
            Challenges/Setup pages do. */}
        {canAct && (
          <StepUpPanel stepUpUntil={stepUpUntil} onStepUp={setStepUpUntil} nowMs={nowMs}
            note="Confirm your identity to save or publish the side quest." />
        )}
        {actionError !== null && !needsConfirm && (
          <ErrorBanner error={actionError} title="Side quest action failed" />
        )}

        {canAct && openDraft === null && (
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <Button
              variant="primary"
              size="sm"
              disabled={busy || stepUpUntil === null || stepUpUntil < nowMs}
              onClick={() => void runAction(async () => {
                setActionError(null)
                try {
                  await createRevision.mutateAsync(buildContent(form))
                  setFormVersion(null)
                  setFormFingerprint(null)
                  invalidate()
                } catch (err) {
                  setActionError(err)
                }
              })}
            >
              New draft revision
            </Button>
            <span className="muted small">
              Confirm identity first; the console keeps one open draft at a time.
            </span>
          </div>
        )}

        <div style={{ display: 'grid', gap: 12 }}>
          <Field label="Title" htmlFor="sq-title" required>
            <input
              id="sq-title"
              className="input"
              value={form.title}
              onChange={(e) => setForm({ ...form, title: e.target.value })}
              maxLength={200}
            />
          </Field>
          <Field label="Objective" htmlFor="sq-objective" required>
            <input
              id="sq-objective"
              className="input"
              value={form.objective}
              onChange={(e) => setForm({ ...form, objective: e.target.value })}
              maxLength={2000}
            />
          </Field>
          <Field label="Participant instructions" htmlFor="sq-instructions" required
            hint="Shown to participants in the gated Level 3 workspace; rendered as plain text.">
            <textarea
              id="sq-instructions"
              className="input"
              rows={6}
              value={form.participant_instructions}
              onChange={(e) => setForm({ ...form, participant_instructions: e.target.value })}
            />
          </Field>
          <Field label="Allowed files and resources" htmlFor="sq-files" hint="One per line.">
            <textarea
              id="sq-files"
              className="input"
              rows={3}
              value={form.allowed_files_text}
              onChange={(e) => setForm({ ...form, allowed_files_text: e.target.value })}
            />
          </Field>
          <Field label="Deliverables" htmlFor="sq-deliverables" hint="One per line." required>
            <textarea
              id="sq-deliverables"
              className="input"
              rows={3}
              value={form.deliverables_text}
              onChange={(e) => setForm({ ...form, deliverables_text: e.target.value })}
            />
          </Field>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
            <Field label="Deadline" htmlFor="sq-deadline-mode">
              <select
                id="sq-deadline-mode"
                className="select"
                value={form.deadline_mode}
                onChange={(e) => setForm({ ...form, deadline_mode: e.target.value as SidequestContent['deadline_mode'] })}
              >
                <option value="level_window">Use the Level 3 level window</option>
                <option value="explicit">Explicit deadline (recorded)</option>
              </select>
            </Field>
            {form.deadline_mode === 'explicit' && (
              <Field label="Explicit deadline" htmlFor="sq-deadline" hint="Recorded policy; the server timer stays authoritative.">
                <input
                  id="sq-deadline"
                  className="input"
                  type="datetime-local"
                  value={form.explicit_deadline}
                  onChange={(e) => setForm({ ...form, explicit_deadline: e.target.value })}
                />
              </Field>
            )}
            <Field label="Maximum points" htmlFor="sq-max-points" required
              hint="Must equal the frozen side-quest cap in the event config; the ledger enforces that cap.">
              <input
                id="sq-max-points"
                className="input"
                inputMode="decimal"
                value={form.max_points}
                onChange={(e) => setForm({ ...form, max_points: e.target.value })}
              />
            </Field>
            <Field label="Evaluation mode" htmlFor="sq-eval-mode"
              hint="Automated evaluation has no runner yet (ADR-010) and cannot be published.">
              <select
                id="sq-eval-mode"
                className="select"
                value={form.evaluation_mode}
                onChange={(e) => setForm({ ...form, evaluation_mode: e.target.value as SidequestContent['evaluation_mode'] })}
              >
                <option value="manual_review">Manual reviewer decision</option>
                <option value="organizer_test_result">Organizer-recorded test result</option>
              </select>
            </Field>
            <Field label="Scope" htmlFor="sq-scope" required>
              <select
                id="sq-scope"
                className="select"
                value={form.scope}
                onChange={(e) => setForm({ ...form, scope: e.target.value as SidequestContent['scope'] })}
              >
                <option value="team">Team</option>
                <option value="individual">Individual</option>
              </select>
            </Field>
            <Field label="Submission limit" htmlFor="sq-max-submissions" required>
              <input
                id="sq-max-submissions"
                className="input"
                type="number"
                min={1}
                max={100}
                value={form.max_submissions}
                onChange={(e) => setForm({ ...form, max_submissions: Math.max(1, Number(e.target.value) || 1) })}
              />
            </Field>
            <Field label="Late submissions" htmlFor="sq-late">
              <select
                id="sq-late"
                className="select"
                value={form.late_policy}
                onChange={(e) => setForm({ ...form, late_policy: e.target.value as SidequestContent['late_policy'] })}
              >
                <option value="not_accepted">Not accepted</option>
                <option value="grace_window">Accepted within the grace window</option>
              </select>
            </Field>
          </div>
          <Field label="Eligibility" htmlFor="sq-eligibility" required>
            <textarea
              id="sq-eligibility"
              className="input"
              rows={2}
              value={form.eligibility}
              onChange={(e) => setForm({ ...form, eligibility: e.target.value })}
            />
          </Field>
          <Field label="Review states" htmlFor="sq-review-states" hint="One per line; shown to reviewers only.">
            <textarea
              id="sq-review-states"
              className="input"
              rows={3}
              value={form.review_states_text}
              onChange={(e) => setForm({ ...form, review_states_text: e.target.value })}
            />
          </Field>
          <Field label="Appeal handling" htmlFor="sq-appeals" required>
            <textarea
              id="sq-appeals"
              className="input"
              rows={2}
              value={form.appeal_handling}
              onChange={(e) => setForm({ ...form, appeal_handling: e.target.value })}
            />
          </Field>
          <div>
            <span className="overline">Rubric (reviewer facing)</span>
            {form.rubric.map((row, index) => (
              <div key={index} style={{ display: 'grid', gridTemplateColumns: '1fr 2fr auto', gap: 8, marginBottom: 8 }}>
                <input
                  className="input"
                  aria-label={`Rubric criterion ${index + 1}`}
                  placeholder="Criterion"
                  value={row.criterion}
                  onChange={(e) => {
                    const rubric = [...form.rubric]
                    rubric[index] = { ...rubric[index], criterion: e.target.value }
                    setForm({ ...form, rubric })
                  }}
                />
                <input
                  className="input"
                  aria-label={`Rubric guidance ${index + 1}`}
                  placeholder="Reviewer guidance"
                  value={row.guidance}
                  onChange={(e) => {
                    const rubric = [...form.rubric]
                    rubric[index] = { ...rubric[index], guidance: e.target.value }
                    setForm({ ...form, rubric })
                  }}
                />
                <Button
                  size="sm"
                  disabled={form.rubric.length <= 1}
                  onClick={() => setForm({ ...form, rubric: form.rubric.filter((_, i) => i !== index) })}
                >
                  Remove
                </Button>
              </div>
            ))}
            <Button size="sm" onClick={() => setForm({ ...form, rubric: [...form.rubric, { criterion: '', guidance: '' }] })}>
              Add rubric criterion
            </Button>
          </div>
          <Field label="Rubric notes" htmlFor="sq-rubric-notes" hint="Reviewer facing; optional.">
            <textarea
              id="sq-rubric-notes"
              className="input"
              rows={2}
              value={form.rubric_notes}
              onChange={(e) => setForm({ ...form, rubric_notes: e.target.value })}
            />
          </Field>
        </div>

        {canAct && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <Button
              variant="primary"
              size="sm"
              disabled={busy || stepUpUntil === null || stepUpUntil < nowMs}
              onClick={() => void saveDraft()}
            >
              {formVersion === null ? 'Save draft' : 'Save draft changes'}
            </Button>
            <Button size="sm" disabled={formVersion === null || previewAudience !== null}
              onClick={() => setPreviewAudience('participant')}>
              Participant preview
            </Button>
            <Button size="sm" disabled={formVersion === null || previewAudience !== null}
              onClick={() => setPreviewAudience('reviewer')}>
              Reviewer preview
            </Button>
            {previewAudience !== null && (
              <Button size="sm" onClick={() => setPreviewAudience(null)}>Close preview</Button>
            )}
          </div>
        )}

        {previewAudience !== null && (
          <Panel
            title={previewAudience === 'participant' ? 'Participant preview' : 'Reviewer rubric preview'}
            as="aside"
          >
            {previewQ.isError ? (
              <ErrorBanner error={previewQ.error} onRetry={() => void previewQ.refetch()} />
            ) : previewQ.data ? (
              previewAudience === 'participant' ? (
                <ParticipantPreview preview={previewQ.data.preview} />
              ) : (
                <ReviewerPreview preview={previewQ.data.preview} />
              )
            ) : (
              <LoadingShell label="Loading preview" />
            )}
          </Panel>
        )}

        {canAct && openDraft !== null && (
          <div style={{ display: 'grid', gap: 8 }}>
            <Field label="Publish reason" htmlFor="sq-publish-reason" required
              hint="Publishing freezes this revision with an audited reason; corrections are a new revision.">
              <input
                id="sq-publish-reason"
                className="input"
                value={publishReason}
                onChange={(e) => setPublishReason(e.target.value)}
                maxLength={500}
              />
            </Field>
            <ConfirmButton
              variant="primary"
              label={`Publish revision ${formVersion}`}
              confirmLabel="Confirm publish"
              disabled={
                busy ||
                publishReason.trim().length < 4 ||
                stepUpUntil === null ||
                stepUpUntil < nowMs
              }
              onConfirm={() => void publishDraft()}
            />
            <span className="muted small">
              Allowed before the Level 3 stage starts. The published max points must equal the frozen
              event-config cap; the readiness gate re-checks the frozen package before go-live.
            </span>
          </div>
        )}

        {!canAct && (
          <EmptyState
            title="Read only"
            note="Your role can view the side quest but cannot author or publish revisions."
          />
        )}
      </div>
    </Panel>
  )
}

export default function SidequestEditor() {
  const { user } = useAuth()
  const { eventId } = useSelectedEvent()
  return <SidequestSection eventId={eventId} role={user?.role ?? null} />
}
