import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SHOW_DELAY, createHoverTips, formatShortcuts, placeTip } from './hoverTips'

const viewport = { width: 800, height: 600 }
const rect = (left, top, width, height) => ({
  left,
  top,
  width,
  height,
  right: left + width,
  bottom: top + height
})

describe('placing hover tips', () => {
  it('centers the tip below the element and flips it above near the bottom edge', () => {
    expect(placeTip(rect(100, 100, 40, 20), { width: 80, height: 24 }, viewport)).toEqual({
      x: 80,
      y: 126,
      placement: 'bottom'
    })
    expect(placeTip(rect(100, 570, 40, 20), { width: 80, height: 24 }, viewport)).toEqual({
      x: 80,
      y: 540,
      placement: 'top'
    })
  })

  it('keeps the tip inside the window and honours a requested side', () => {
    expect(placeTip(rect(0, 100, 20, 20), { width: 120, height: 24 }, viewport).x).toBe(8)
    expect(placeTip(rect(790, 100, 10, 20), { width: 120, height: 24 }, viewport).x).toBe(672)
    expect(
      placeTip(rect(10, 100, 180, 30), { width: 90, height: 24 }, viewport, { side: 'right' })
    ).toEqual({ x: 196, y: 103, placement: 'right' })
    expect(
      placeTip(rect(700, 100, 90, 30), { width: 90, height: 24 }, viewport, { side: 'right' })
    ).toMatchObject({ x: 604, placement: 'left' })
  })
})

describe('shortcut chips', () => {
  it('writes aria-keyshortcuts the way the keys are labelled', () => {
    expect(formatShortcuts('Control+Shift+S')).toEqual(['Ctrl+Shift+S'])
    expect(formatShortcuts(' Control+Equal  Control+Plus ')).toEqual(['Ctrl+Equal', 'Ctrl+Plus'])
    expect(formatShortcuts(null)).toEqual([])
  })
})

// 只实现提示用到的少量 DOM 接口。
function element({ tip, title, text = '', attributes = {}, parent = null } = {}) {
  const attrs = new Map(Object.entries(attributes))
  if (tip !== undefined) attrs.set('data-tip', tip)
  if (title !== undefined) attrs.set('title', title)
  const node = {
    parent,
    isConnected: true,
    textContent: text,
    innerText: text,
    getAttribute: (name) => (attrs.has(name) ? attrs.get(name) : null),
    setAttribute: (name, value) => attrs.set(name, String(value)),
    removeAttribute: (name) => attrs.delete(name),
    hasAttribute: (name) => attrs.has(name),
    closest(selector) {
      for (let item = node; item; item = item.parent) {
        if (selector.includes('[title]') && item.hasAttribute('title')) return item
        if (selector.includes('[data-tip]') && item.hasAttribute('data-tip')) return item
      }
      return null
    },
    contains(other) {
      for (let item = other; item; item = item.parent) if (item === node) return true
      return false
    },
    matches: () => true,
    querySelectorAll: () => []
  }
  return node
}

function setup() {
  let notify
  vi.stubGlobal(
    'MutationObserver',
    class {
      constructor(callback) {
        notify = callback
      }
      observe() {}
      disconnect() {}
      takeRecords() {
        return []
      }
    }
  )
  const listeners = {}
  const root = {
    addEventListener: (name, listener) => (listeners[name] = listener),
    removeEventListener: (name) => delete listeners[name],
    defaultView: null
  }
  let clock = 0
  const show = vi.fn()
  const hide = vi.fn()
  const tips = createHoverTips({ root, show, hide, now: () => clock })
  const fire = (name, event = {}) => listeners[name]?.({ pointerType: 'mouse', ...event })
  const advance = (ms) => {
    clock += ms
    vi.advanceTimersByTime(ms)
  }
  function update(target, attributeName, value) {
    if (value === null) target.removeAttribute(attributeName)
    else target.setAttribute(attributeName, value)
    notify([{ target, attributeName }])
  }
  return { tips, show, hide, fire, advance, update }
}

describe('shared hover tips', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('shows the nearest hint after a short wait without creating a native title', () => {
    const { show, hide, fire, advance } = setup()
    const group = element({ tip: '游戏日' })
    const button = element({ parent: group, tip: '今日任务' })
    const icon = element({ parent: button })
    fire('pointerover', { target: icon })
    advance(SHOW_DELAY - 1)
    expect(show).not.toHaveBeenCalled()
    advance(1)
    expect(show).toHaveBeenCalledWith(button, '今日任务', [])
    expect(icon.closest('[title]')).toBeNull()
    fire('pointerout', { target: icon, relatedTarget: null })
    expect(hide).toHaveBeenCalledTimes(1)
    expect(icon.closest('[title]')).toBeNull()
  })

  it('shows the next tip at once while moving across neighbouring controls', () => {
    const { show, fire, advance } = setup()
    const first = element({ tip: '刷新' })
    const second = element({ tip: '设置' })
    fire('pointerover', { target: first })
    advance(SHOW_DELAY)
    fire('pointerout', { target: first, relatedTarget: second })
    fire('pointerover', { target: second })
    advance(0)
    expect(show).toHaveBeenLastCalledWith(second, '设置', [])
  })

  it('keeps names for icon buttons and skips titles that repeat visible text', () => {
    const { show, fire, advance } = setup()
    const icon = element({ tip: '删除' })
    fire('pointerover', { target: icon })
    expect(icon.getAttribute('aria-label')).toBe('删除')
    fire('pointerout', { target: icon, relatedTarget: null })
    expect(icon.hasAttribute('aria-label')).toBe(false)

    const link = element({ tip: '排班编辑', text: '排班编辑' })
    fire('pointerover', { target: link })
    advance(SHOW_DELAY * 2)
    expect(show).not.toHaveBeenCalled()
    expect(link.hasAttribute('title')).toBe(false)
  })

  it('hides on press without bringing the native tip back, and ignores touch', () => {
    const { show, hide, fire, advance } = setup()
    const button = element({ tip: '导出', attributes: { 'aria-keyshortcuts': 'Control+E' } })
    fire('pointerover', { target: button })
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledWith(button, '导出', ['Ctrl+E'])
    fire('pointerdown', { target: button })
    expect(hide).toHaveBeenCalledTimes(1)
    expect(button.hasAttribute('title')).toBe(false)

    const other = element({ title: '复制' })
    fire('pointerover', { target: other, pointerType: 'touch' })
    expect(other.hasAttribute('title')).toBe(true)
  })

  it('blocks inherited native titles even while keyboard focus moves elsewhere', () => {
    const { show, fire, advance } = setup()
    const parent = element({ title: '游戏日' })
    const child = element({ parent, title: '今日任务' })
    const input = element({ tip: '查找' })
    fire('pointerover', { target: child })
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledWith(child, '今日任务', [])
    expect(child.closest('[title]')?.getAttribute('title')).toBe('')
    fire('focusin', { target: input })
    advance(SHOW_DELAY)
    expect(show).toHaveBeenLastCalledWith(input, '查找', [])
    fire('keydown', { key: 'Escape' })
    expect(child.closest('[title]')?.getAttribute('title')).toBe('')
    fire('pointerdown', { target: child })
    fire('focusout', { target: input })
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledTimes(2)
    expect(child.getAttribute('title')).toBe('')
    expect(child.getAttribute('aria-label')).toBe('今日任务')
    fire('pointerout', { target: child, relatedTarget: null })
    expect(child.getAttribute('title')).toBe('今日任务')
    expect(child.hasAttribute('aria-label')).toBe(false)
  })

  it('keeps the native description while the pointer stays behind after Tab', () => {
    const { fire, update } = setup()
    const button = element({ text: '导出', title: '导出设施甘特图' })
    fire('focusin', { target: button })
    fire('pointerover', { target: button })
    fire('focusout', { target: button })
    fire('focusin', { target: element({ tip: '下一周期' }) })
    expect(button.getAttribute('aria-description')).toBe('导出设施甘特图')
    update(button, 'title', '导出高清图片')
    expect(button.getAttribute('aria-description')).toBe('导出高清图片')
    fire('pointerout', { target: button })
    expect(button.getAttribute('title')).toBe('导出高清图片')
    expect(button.hasAttribute('aria-description')).toBe(false)
  })

  it('honours an empty hint and blocks native ancestors under custom hints', () => {
    const { show, tips, fire, advance } = setup()
    const parent = element({ title: '列表' })
    const item = element({ parent, tip: '记录' })
    const portrait = element({ parent: item, tip: '' })
    fire('pointerover', { target: portrait })
    advance(SHOW_DELAY)
    expect(show).not.toHaveBeenCalled()
    expect(parent.getAttribute('title')).toBe('')
    fire('pointerover', { target: item })
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledWith(item, '记录', [])
    tips.destroy()
    expect(parent.getAttribute('title')).toBe('列表')
  })

  it('updates and clears a third-party title added under a stationary pointer', () => {
    const { show, hide, fire, advance, update } = setup()
    const select = element({ text: '选项' })
    fire('pointerover', { target: select })
    update(select, 'title', '当前选项')
    expect(select.getAttribute('title')).toBe('')
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledWith(select, '当前选项', [])
    update(select, 'title', '已选择')
    expect(select.getAttribute('title')).toBe('')
    expect(show).toHaveBeenLastCalledWith(select, '已选择', [])
    select.setAttribute('aria-description', '控件说明')
    update(select, 'title', null)
    expect(hide).toHaveBeenCalledOnce()
    fire('pointerout', { target: select })
    expect(select.hasAttribute('title')).toBe(false)
    expect(select.getAttribute('aria-description')).toBe('控件说明')
  })

  it('shows newly available help without reopening a dismissed hint on refresh', () => {
    const { show, hide, fire, advance, update } = setup()
    const button = element({ tip: '' })
    fire('pointerover', { target: button })
    update(button, 'data-tip', '复制')
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledWith(button, '复制', [])
    update(button, 'data-tip', '已复制')
    expect(show).toHaveBeenLastCalledWith(button, '已复制', [])
    fire('keydown', { key: 'Escape' })
    expect(hide).toHaveBeenCalledOnce()
    update(button, 'data-tip', '复制')
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledTimes(2)
  })

  it('shows a keyboard hint even when the pointer is already over the same visible text', () => {
    const { show, fire, advance } = setup()
    const button = element({ tip: '设置', text: '设置' })
    fire('pointerover', { target: button })
    advance(SHOW_DELAY)
    expect(show).not.toHaveBeenCalled()
    fire('focusin', { target: button })
    advance(SHOW_DELAY)
    expect(show).toHaveBeenCalledWith(button, '设置', [])
  })
})
