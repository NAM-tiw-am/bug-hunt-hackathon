// Resolve /app/workspace to the participant's current level workspace.
//
// The v1 single-round workspace URL is superseded by the four-level flow, so
// this route forwards to the level the server says the caller is on (F-G-17).

import { useQuery } from '@tanstack/react-query'
import { Navigate } from 'react-router-dom'

import { api } from '../../lib/api'
import type { LevelsResponse } from '../../lib/api-levels'

export default function WorkspaceRedirect() {
  const { data, isLoading } = useQuery({
    queryKey: ['levels'],
    queryFn: () => api<LevelsResponse>('/v1/levels'),
  })

  if (isLoading || !data) return null
  const levelNo = data.pointer?.level_no
  if (!levelNo) return <Navigate to="/dashboard" replace />
  return <Navigate to={`/level/${levelNo}/run`} replace />
}