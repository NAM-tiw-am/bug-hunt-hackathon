import { useState } from 'react'
import Challenges from './Challenges'
import GroundTruthBugs from './GroundTruthBugs'
import GroundTruthFlags from './GroundTruthFlags'

/**
 * Challenge tools consolidates the three real-API surfaces that used to be
 * orphaned routes: challenge content (create/upload/freeze/publish), ground
 * truth bugs and ground truth CTF flags. The content tab's event picker
 * writes the shared shell selection (issue #106); the bug and flag tabs keep
 * their own event pickers, and each tab keeps its own step-up panel. Nothing
 * here reads the mock admin store.
 */
type TabKey = 'content' | 'bugs' | 'flags'

export default function AdminChallengeTools() {
  const [tab, setTab] = useState<TabKey>('content')
  return (
    <div className="stack-lg">
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'content'} className={`tab ${tab === 'content' ? 'active' : ''}`} onClick={() => setTab('content')}>
          Challenge content
        </button>
        <button role="tab" aria-selected={tab === 'bugs'} className={`tab ${tab === 'bugs' ? 'active' : ''}`} onClick={() => setTab('bugs')}>
          Ground truth bugs
        </button>
        <button role="tab" aria-selected={tab === 'flags'} className={`tab ${tab === 'flags' ? 'active' : ''}`} onClick={() => setTab('flags')}>
          Ground truth flags
        </button>
      </div>
      {tab === 'content' && <Challenges />}
      {tab === 'bugs' && <GroundTruthBugs />}
      {tab === 'flags' && <GroundTruthFlags />}
    </div>
  )
}
