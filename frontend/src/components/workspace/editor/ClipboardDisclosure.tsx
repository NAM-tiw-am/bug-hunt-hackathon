// Honest clipboard policy disclosure (v3.6 section 10.1.1).
//
// Shows the participant exactly what the current level allows and blocks,
// plus the deterrent disclosure stating plainly that OS clipboard operations,
// screenshots, OCR, browser developer tools, assistive technology, another
// device, and manual retyping remain possible.

import type { JSX } from 'react'
import {
  CLIPBOARD_DISCLOSURE,
  policyDecision,
} from '../../../lib/workspace-sync/clipboard-policy'
import type { ClipboardAction, ClipboardPolicy } from '../../../lib/workspace-sync/clipboard-policy'
import { Chip } from '../../../ui/components'

const ACTIONS: ClipboardAction[] = ['copy', 'cut', 'paste', 'drop']

export function ClipboardDisclosure({ policy }: { policy: ClipboardPolicy }): JSX.Element {
  const allowed = ACTIONS.filter((action) => policyDecision(policy, action) === 'allowed')
  const blocked = ACTIONS.filter((action) => policyDecision(policy, action) !== 'allowed')

  return (
    <div className="stack" style={{ gap: 6 }} role="note" aria-label="Clipboard policy">
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        <Chip tone={policy.level === 3 ? 'ok' : 'warn'}>{`level ${policy.level} clipboard policy`}</Chip>
        {allowed.map((action) => (
          <Chip key={action} tone="ok">
            {`${action} allowed`}
          </Chip>
        ))}
        {blocked.map((action) => (
          <Chip key={action} tone="danger">
            {`${action} blocked`}
          </Chip>
        ))}
        {policy.readOnly && <Chip tone="info">line selection available</Chip>}
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        {CLIPBOARD_DISCLOSURE}
      </p>
    </div>
  )
}
