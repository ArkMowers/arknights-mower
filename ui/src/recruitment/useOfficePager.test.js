import { effectScope, nextTick, shallowRef } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { officePages } from './officeDetails'
import { useOfficePager } from './useOfficePager'

function mountPager() {
  const speed = { key: 'speed' }
  const rest = { key: 'rest', people: [{}, {}, {}] }
  const save = { key: 'save' }
  const pages = shallowRef(officePages([speed, rest, save]))
  const rows = [speed, rest, save].map(() => ({
    focus: vi.fn(),
    classList: { contains: () => false }
  }))
  const head = { focus: vi.fn() }
  const list = { children: rows, classList: { remove: vi.fn() } }
  const root = shallowRef({
    querySelector: (selector) => ({ '.oi-inside-head': head, '.oi-list': list })[selector]
  })
  const scope = effectScope()
  const pager = scope.run(() => useOfficePager(root, pages))
  const key = (key) =>
    pager.keydown({
      key,
      target: { closest: () => null },
      preventDefault: vi.fn(),
      stopPropagation: vi.fn()
    })
  return {
    pager,
    head,
    rows,
    key,
    scope,
    setMetrics: (...metrics) => {
      pages.value = officePages(metrics)
    },
    speed,
    save
  }
}

afterEach(() => vi.unstubAllGlobals())

it('切换恢复中的干员时导航保持同一行，返回后焦点落在当前指标', async () => {
  vi.stubGlobal('window', { matchMedia: () => ({ matches: true }) })
  const { pager, head, rows, key, scope } = mountPager()
  try {
    await pager.open(0, rows[0])
    expect(head.focus).toHaveBeenCalledWith({ preventScroll: true })
    key('ArrowDown')
    expect(pager.selected.value.key).toBe('rest-0')
    key('PageDown')
    expect(pager.selected.value.key).toBe('rest-1')
    expect(pager.railPosition.value).toBe(1)
    key('Escape')
    await nextTick()
    expect(pager.visible.value).toBe(false)
    expect(rows[1].focus).toHaveBeenCalledWith({ preventScroll: true })
    expect(rows[0].focus).not.toHaveBeenCalled()
  } finally {
    scope.stop()
  }
})

it('排班更新后跟随原指标，当前指标移除时收回详情', async () => {
  const { pager, rows, scope, setMetrics, speed, save } = mountPager()
  try {
    await pager.open(2, rows[2])
    expect(pager.position.value).toBe(3)
    setMetrics(speed, save)
    await nextTick()
    expect(pager.selected.value.key).toBe('save-0')
    expect(pager.railPosition.value).toBe(1)
    setMetrics(speed)
    await nextTick()
    expect(pager.opened.value).toBe(false)
    expect(pager.visible.value).toBe(false)
    await pager.open(0, rows[0])
    expect(pager.selected.value.key).toBe('speed-0')
  } finally {
    scope.stop()
  }
})
