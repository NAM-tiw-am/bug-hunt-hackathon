// Render tests for the arena-shaped shared primitives (looksWant round):
// PageHeader, Stat/StatGrid, Progress, and Tabs in src/ui/components.tsx.
//
// These primitives are composition shapes only; the suites assert the
// markup contract (structure, aria semantics, tone classes, disabled tab
// behavior) so pages in later rounds can adopt them without regressing
// accessibility. No fixture data: values are plain strings and numbers.

import { test } from 'node:test'
import { useState } from 'react'
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { startHarness, hasText, assert } from './harness.mjs'

async function renderPrimitives(load, element) {
  const html = renderToString(element)
  return html
}

test('PageHeader renders the overline eyebrow, display title, lede, and chip row', async () => {
  const { load, stop } = await startHarness()
  try {
    const { PageHeader, Chip } = await load('/src/ui/components.tsx')
    const html = await renderPrimitives(
      load,
      createElement(
        PageHeader,
        {
          eyebrow: 'Participant console / Fall Back',
          title: 'Competition overview',
          lede: 'Your team, your position, and the work still ahead.',
          chips: createElement(Chip, { tone: 'signal' }, 'Level 2'),
        },
      ),
    )
    assert.ok(html.includes('Participant console / Fall Back'), 'eyebrow renders as overline')
    assert.ok(html.includes('Competition overview'), 'title renders')
    assert.ok(html.includes('page-head__title'), 'title carries the display class')
    assert.ok(html.includes('Your team, your position, and the work still ahead.'), 'lede renders')
    assert.ok(html.includes('page-head__chips'), 'chip row container renders')
    assert.ok(html.includes('Level 2'), 'chip content renders')
  } finally {
    await stop()
  }
})

test('Stat and StatGrid render label, tone-classed value, and sub-line', async () => {
  const { load, stop } = await startHarness()
  try {
    const { Stat, StatGrid } = await load('/src/ui/components.tsx')
    const html = await renderPrimitives(
      load,
      createElement(
        StatGrid,
        { ariaLabel: 'Score position' },
        createElement(Stat, { label: 'Total points', value: '128.5', sub: 'core plus bonus', tone: 'signal' }),
        createElement(Stat, { label: 'Current rank', value: '#2', sub: 'of 12 teams' }),
      ),
    )
    assert.ok(html.includes('stat-grid'), 'grid container renders')
    assert.ok(html.includes('aria-label="Score position"'), 'grid keeps its aria label')
    assert.ok(html.includes('Total points'), 'label renders')
    assert.ok(html.includes('stat-tone-signal'), 'tone class lands on the value')
    assert.ok(hasText(html, '128.5'), 'value renders')
    assert.ok(html.includes('core plus bonus'), 'sub-line renders')
    assert.ok(html.includes('#2'), 'second stat value renders')
  } finally {
    await stop()
  }
})

test('Progress exposes a real progressbar with value metadata and tone', async () => {
  const { load, stop } = await startHarness()
  try {
    const { Progress } = await load('/src/ui/components.tsx')
    const html = await renderPrimitives(
      load,
      createElement('div', null,
        createElement(Progress, { value: 72, total: 120, tone: 'ok', label: 'Level score' }),
        createElement(Progress, { value: 0, total: 0, label: 'Unscored' }),
      ),
    )
    assert.ok(html.includes('role="progressbar"'), 'progressbar role renders')
    assert.ok(html.includes('aria-valuenow="72"'), 'current value is exposed')
    assert.ok(html.includes('aria-valuemax="120"'), 'total is exposed')
    assert.ok(html.includes('aria-label="Level score"'), 'the bar keeps its accessible name')
    assert.ok(html.includes('progress-tone-ok'), 'tone class renders on the bar')
    assert.ok(html.includes('width:60%'), 'fill width matches the rounded ratio (72 of 120)')
    // Degenerate ratio (no total yet): the bar stays inert and honest.
    assert.ok(html.includes('aria-label="Unscored"'), 'degenerate bar keeps its label')
    assert.ok(!html.includes('aria-valuemax="0"'), 'no zero total is published as a max')
  } finally {
    await stop()
  }
})

test('Tabs render tablist semantics, active state, and disabled tabs stay labeled', async () => {
  const { load, stop } = await startHarness()
  try {
    const { Tabs } = await load('/src/ui/components.tsx')
    let selected = 'overview'
    function Demo() {
      const [active, setActive] = useState(selected)
      selected = active
      return createElement(Tabs, {
        tabs: [
          { id: 'overview', label: 'Overview' },
          { id: 'detail', label: 'Detail' },
          { id: 'locked', label: 'Locked view', disabled: true },
        ],
        active,
        onChange: setActive,
        ariaLabel: 'Results views',
      })
    }
    const html = await renderPrimitives(load, createElement(Demo))
    assert.ok(html.includes('role="tablist"'), 'tablist role renders')
    assert.ok(html.includes('aria-label="Results views"'), 'tablist keeps its accessible name')
    assert.ok(html.includes('aria-selected="true"'), 'the active tab is selected')
    assert.ok(html.includes('is-active'), 'the active tab carries the visual class')
    assert.ok(html.includes('>Locked view</button>'), 'a disabled tab keeps its label for assistive tech')
    assert.ok(html.includes('disabled'), 'the disabled tab is inert')
  } finally {
    await stop()
  }
})
