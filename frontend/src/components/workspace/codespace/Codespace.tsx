// Codespace chrome components (/level/:n/run).
//
// Presentational furniture for the VS Code-shaped workspace composition:
// activity rail, explorer sidebar, editor file tabs, resizable right dock,
// collapsible bottom panel, status bar. All styling rides codespace.css on
// doctrine tokens; every value shown comes from props the page fills from
// server queries - no demo data, no hardcoded identifiers.

import { useMemo, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import type { JSX, ComponentType } from 'react'
import { CrossIcon, FolderIcon } from '../../../ui/icons'
import { FileTree } from '../CodeViewer'
import './codespace.css'

/* ---------- activity rail ---------- */

export interface RailItem {
  id: string
  label: string
  icon: ComponentType<{ size?: number }>
  active: boolean
  onSelect: () => void
  badge?: number
}

export function ActivityRail({ items }: { items: RailItem[] }): JSX.Element {
  return (
    <nav className="cs-rail" aria-label="Workspace views">
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          className={`cs-rail__btn ${item.active ? 'is-active' : ''}`}
          title={item.label}
          aria-label={item.label}
          aria-pressed={item.active}
          onClick={item.onSelect}
        >
          <item.icon size={17} />
          {typeof item.badge === 'number' && item.badge > 0 && (
            <span className="sr-only">{`, ${item.badge} pending`}</span>
          )}
        </button>
      ))}
    </nav>
  )
}

/* ---------- primary sidebar: repository explorer ---------- */

export function ExplorerSidebar(props: {
  files: Array<{ path: string; lang: string; size_bytes: number; line_count: number }>
  activePath: string | null
  editedPaths: string[]
  openEditors: string[]
  onSelect: (path: string) => void
}): JSX.Element {
  const { files, activePath, editedPaths, openEditors, onSelect } = props
  const [filter, setFilter] = useState('')
  const needle = filter.trim().toLowerCase()
  const visible = useMemo(
    () => (needle ? files.filter((file) => file.path.toLowerCase().includes(needle)) : files),
    [files, needle],
  )
  const edited = useMemo(() => new Set(editedPaths), [editedPaths])

  return (
    <aside className="cs-sidebar" aria-label="Repository explorer">
      <div className="cs-sidebar__head">
        <span>Repository files</span>
      </div>
      <label className="cs-sidebar__search">
        <input
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          placeholder="Search files"
          aria-label="Search files in this repository"
        />
      </label>
      <div className="cs-sidebar__tree">
        <FileTree files={visible} activePath={activePath} onSelect={onSelect} />
      </div>
      {openEditors.length > 0 && (
        <div className="cs-recent">
          <div className="cs-recent__head">Open editors</div>
          {openEditors.map((path) => (
            <button
              key={path}
              type="button"
              className={`cs-recent__row ${path === activePath ? 'is-active' : ''}`}
              onClick={() => onSelect(path)}
              title={path}
            >
              {edited.has(path) && <i className="cs-tab__dirty" aria-label="edited" />}
              <span className="cs-recent__name">{path}</span>
            </button>
          ))}
        </div>
      )}
    </aside>
  )
}

/* ---------- editor group: file tabs ---------- */

export function EditorFileTabs(props: {
  tabs: string[]
  activePath: string | null
  editedPaths: string[]
  onSelect: (path: string) => void
  onClose: (path: string) => void
}): JSX.Element | null {
  const { tabs, activePath, editedPaths, onSelect, onClose } = props
  const edited = useMemo(() => new Set(editedPaths), [editedPaths])
  if (tabs.length === 0) return null
  return (
    <div className="cs-tabs" role="tablist" aria-label="Open editors">
      {tabs.map((path) => (
        <div
          key={path}
          role="presentation"
          className={`cs-tab ${path === activePath ? 'is-active' : ''}`}
        >
          <button
            type="button"
            role="tab"
            aria-selected={path === activePath}
            className="cs-tab__name"
            onClick={() => onSelect(path)}
            title={path}
          >
            {path.split('/').pop()}
            {edited.has(path) && <i className="cs-tab__dirty" aria-label="edited" />}
          </button>
          <button
            type="button"
            className="cs-tab__close"
            aria-label={`Close ${path}`}
            onClick={() => onClose(path)}
          >
            <CrossIcon size={11} />
          </button>
        </div>
      ))}
    </div>
  )
}

/* ---------- right dock (resizable, collapsible) ---------- */

const DOCK_MIN = 260
const DOCK_MAX = 520

export interface DockTab {
  id: string
  label: string
}

export function WorkspaceDock(props: {
  tabs: DockTab[]
  activeTab: string
  onTab: (id: string) => void
  collapsed: boolean
  onCollapsed: (collapsed: boolean) => void
  width: number
  onWidth: (width: number) => void
  children: ReactNode
}): JSX.Element {
  const { tabs, activeTab, onTab, collapsed, onCollapsed, width, onWidth, children } = props

  const startResize = (event: ReactPointerEvent) => {
    event.preventDefault()
    const move = (moveEvent: PointerEvent) => {
      const next = Math.max(DOCK_MIN, Math.min(DOCK_MAX, window.innerWidth - moveEvent.clientX))
      onWidth(next)
    }
    const stop = () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', stop)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', stop)
  }

  if (collapsed) {
    return (
      <button
        type="button"
        className="cs-dock-reopen"
        onClick={() => onCollapsed(false)}
        aria-label="Open side panel"
        title="Open side panel"
      >
        <FolderIcon size={14} />
      </button>
    )
  }

  return (
    <>
      <div
        className="cs-resizer"
        role="separator"
        aria-label="Resize side panel"
        aria-orientation="vertical"
        tabIndex={0}
        onPointerDown={startResize}
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft') onWidth(Math.max(DOCK_MIN, width - 16))
          if (event.key === 'ArrowRight') onWidth(Math.min(DOCK_MAX, width + 16))
        }}
      />
      <aside className="cs-dock" style={{ width }} aria-label="Workspace side panel">
        <div className="cs-dock__head" role="tablist" aria-label="Side panel views">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={tab.id === activeTab}
              className={`cs-dock__tab ${tab.id === activeTab ? 'is-active' : ''}`}
              onClick={() => onTab(tab.id)}
            >
              {tab.label}
            </button>
          ))}
          <button
            type="button"
            className="cs-dock__collapse"
            onClick={() => onCollapsed(true)}
            aria-label="Close side panel"
            title="Close side panel"
          >
            <CrossIcon size={12} />
          </button>
        </div>
        <div className="cs-dock__body" role="tabpanel">
          {children}
        </div>
      </aside>
    </>
  )
}

/* ---------- bottom panel (collapsible) ---------- */

export function BottomPanel(props: {
  open: boolean
  onOpen: (open: boolean) => void
  tabs: DockTab[]
  activeTab: string
  onTab: (id: string) => void
  children: ReactNode
}): JSX.Element {
  const { open, onOpen, tabs, activeTab, onTab, children } = props
  return (
    <section className="cs-bottom" aria-label="Workspace bottom panel">
      <div className="cs-bottom__bar">
        <button
          type="button"
          className="cs-bottom__toggle"
          aria-expanded={open}
          onClick={() => onOpen(!open)}
        >
          <span aria-hidden="true">{open ? '▾' : '▸'}</span>
          Panel
        </button>
        <div className="cs-bottom__tabs" role="tablist" aria-label="Bottom panel views">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={tab.id === activeTab}
              className={`cs-bottom__tab ${tab.id === activeTab ? 'is-active' : ''}`}
              onClick={() => {
                onTab(tab.id)
                onOpen(true)
              }}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>
      {open && (
        <div className="cs-bottom__body" role="tabpanel">
          {children}
        </div>
      )}
    </section>
  )
}

/* ---------- status bar ---------- */

export function CodespaceStatusBar(props: { left: ReactNode; right?: ReactNode }): JSX.Element {
  const { left, right } = props
  return (
    <footer className="cs-status" aria-label="Workspace status">
      {left}
      <span className="cs-status__spacer" />
      {right}
    </footer>
  )
}
