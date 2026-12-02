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
function element({ title, text = '', attributes = {}, parent = null } = {}) {
  const attrs = new Map(Object.entries(attributes))
  if (title !== undefined) attrs.set('title', title)
  const node = {
    parent,
    dataset: {},
    isConnected: true,
    textContent: text,
    innerText: text,
    getAttribute: (name) => (attrs.has(name) ? attrs.get(name) : null),
    setAttribute: (name, value) => attrs.set(name, String(value)),
    removeAttribute: (name) => attrs.delete(name),
    hasAttribute: (name) => attrs.has(name),
    closest() {
      for (let item = node; item; item = item.parent) {
        if (item.hasAttribute('title') || item.dataset.mowerTitle !== undefined) return item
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
  return { tips, show, hide, fire, advance, listeners }
}

describe('hover tips for title attributes', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('replaces the native tip after a short wait and gives the title back on leave', () => {
    const { show, hide, fire, advance } = setup()
    const button = element({ title: '收起侧边栏', attributes: { 'aria-label': '收起侧边栏' } })
    fire('pointerover', { target: button })
    // 原生提示立即失效，自己的提示稍后出现。
    expect(button.hasAttribute('title')).toBe(false)
    advance(SHOW_DELAY - 1)
    expect(show).not.toHaveBeenCalled()
    advance(1)
    expect(show).toHaveBeenCalledWith(button, '收起侧边栏', [])
    fire('pointerout', { target: button, relatedTarget: null })
    expect(hide).toHaveBeenCalledTimes(1)
    expect(button.getAttribute('title')).toBe('收起侧边栏')
    expect(button.dataset.mowerTitle).toBeUndefined()
  })

  it('shows the next tip at once while moving across neighbouring controls', () => {
    const { show, fire, advance } = setup()
    const first = element({ title: '刷新' })
    const second = element({ title: '设置' })
    fire('pointerover', { target: first })
    advance(SHOW_DELAY)
    fire('pointerout', { target: first, relatedTarget: second })
    fire('pointerover', { target: second })
    advance(0)
    expect(show).toHaveBeenLastCalledWith(second, '设置', [])
  })

  it('keeps names for icon buttons and skips titles that repeat visible text', () => {
    const { show, fire, advance } = setup()
    const icon = element({ title: '删除' })
    fire('pointerover', { target: icon })
    expect(icon.getAttribute('aria-label')).toBe('删除')
    fire('pointerout', { target: icon, relatedTarget: null })
    expect(icon.hasAttribute('aria-label')).toBe(false)

    const link = element({ title: '排班编辑', text: '排班编辑' })
    fire('pointerover', { target: link })
    advance(SHOW_DELAY * 2)
    expect(show).not.toHaveBeenCalled()
    expect(link.hasAttribute('title')).toBe(false)
  })

  it('hides on press without bringing the native tip back, and ignores touch', () => {
    const { show, hide, fire, advance } = setup()
    const button = element({ title: '导出', attributes: { 'aria-keyshortcuts': 'Control+E' } })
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
})
