import { useArena } from '../state/ArenaProvider'
import IssueWorkspace from './IssueWorkspace'
import RepairWorkspace from './RepairWorkspace'

export default function CurrentLevel() {
  const { currentLevel } = useArena()
  // key={level}: a level change must remount the workspace. Without it, the
  // level 3 -> 4 transition keeps the previous repo's tabs and drafts alive
  // and the final submission lists "changed files" from the wrong repository.
  return currentLevel <= 2 ? (
    <IssueWorkspace key={currentLevel} level={currentLevel} />
  ) : (
    <RepairWorkspace key={currentLevel} level={currentLevel} />
  )
}
