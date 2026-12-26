import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  SMOOTH_TIME,
  approach,
  installSmoothWheel,
  isMouseWheel,
  pendingScrollTop,
  setSmoothScrollEnabled,
  smoothScrollBy,
  smoothScrollIntoView,
  smoothScrollTo,
  stopAllSmoothScroll
} from './smoothScroll'

// 手动推进的帧：每次调用 tick 运行一帧，时间前进 16ms。
function manualFrames() {
  let queue = []
  let now = 0
  return {
    request: (callback) => {
      queue.push(callback)
      return queue.length
    },
    cancel: () => {
      queue = []
    },
    tick(count = 1) {
      for (let i = 0; i < count; i += 1) {
        now += 16
        const callbacks = queue
        queue = []
        for (const callback of callbacks) callback(now)
      }
    }
  }
}

function scroller(top = 0, height = 2000, client = 500) {
  return { scrollTop: top, scrollHeight: height, clientHeight: client }
}

afterEach(() => {
  stopAllSmoothScroll()
  setSmoothScrollEnabled(true)
})

describe('telling a mouse wheel from a touchpad', () => {
  it('smooths wheel notches and leaves touchpad deltas to the browser', () => {
    expect(isMouseWheel({ deltaMode: 0, deltaY: 100, wheelDeltaY: -120 })).toBe(true)
    expect(isMouseWheel({ deltaMode: 0, deltaY: 150, wheelDeltaY: -120 })).toBe(true)
    expect(isMouseWheel({ deltaMode: 1, deltaY: 3 })).toBe(true)
    expect(isMouseWheel({ deltaMode: 0, deltaY: 4.5, wheelDeltaY: -5 })).toBe(false)
    expect(isMouseWheel({ deltaMode: 0, deltaY: 12 })).toBe(false)
  })
})

describe('easing toward the wheel target', () => {
  it('closes most of the distance within a few frames without overshooting', () => {
    expect(approach(0, 100, 0)).toBe(0)
    expect(approach(0, 100, SMOOTH_TIME)).toBeCloseTo(100 * (1 - Math.exp(-1)))
    expect(approach(0, 100, SMOOTH_TIME * 6)).toBeLessThan(100)
    expect(approach(0, 100, SMOOTH_TIME * 6)).toBeGreaterThan(99.7)
  })

  it('adds quick notches to the same target and stops inside the page', () => {
    const frames = manualFrames()
    const element = scroller()
    expect(smoothScrollBy(element, 100, frames)).toBe(100)
    frames.tick()
    expect(element.scrollTop).toBeGreaterThan(0)
    expect(element.scrollTop).toBeLessThan(100)
    // 第二格接在第一格的目标后面。
    expect(smoothScrollBy(element, 100, frames)).toBe(200)
    expect(pendingScrollTop(element)).toBe(200)
    frames.tick(40)
    expect(element.scrollTop).toBe(200)
    expect(pendingScrollTop(element)).toBeNull()
    expect(smoothScrollBy(element, 5000, frames)).toBe(1500)
  })

  it('hands over to the browser when something else moves the page', () => {
    const frames = manualFrames()
    const element = scroller()
    smoothScrollBy(element, 300, frames)
    frames.tick()
    element.scrollTop = 900
    frames.tick()
    expect(element.scrollTop).toBe(900)
    expect(pendingScrollTop(element)).toBeNull()
  })
})

describe('scrolling an element into view', () => {
  // 区域顶部在屏幕 100px 处，高 600px；目标在屏幕 500px 处，上方留 20px 给固定标题。
  function layout(targetTop = 500) {
    const container = {
      scrollTop: 100,
      scrollHeight: 3000,
      clientHeight: 600,
      parentElement: null,
      getBoundingClientRect: () => ({ top: 100, bottom: 700 })
    }
    const doc = {
      body: {},
      documentElement: {},
      scrollingElement: null,
      defaultView: {
        innerHeight: 800,
        getComputedStyle: (node) =>
          node === container ? { overflowY: 'auto' } : { scrollMarginTop: '20px' }
      }
    }
    const target = {
      ownerDocument: doc,
      parentElement: container,
      getBoundingClientRect: () => ({ top: 100 + targetTop - container.scrollTop, height: 40 })
    }
    return { container, target }
  }

  it('aligns the start below the sticky header and skips targets already in view', () => {
    const frames = manualFrames()
    const { container, target } = layout()
    smoothScrollIntoView(target, { block: 'nearest' }, frames)
    expect(pendingScrollTop(container)).toBeNull()
    smoothScrollIntoView(target, { block: 'start' }, frames)
    expect(pendingScrollTop(container)).toBe(480)
    frames.tick(40)
    expect(container.scrollTop).toBe(480)
  })

  it('aligns the same target when requested again before scrolling finishes', () => {
    const frames = manualFrames()
    const { container, target } = layout()
    smoothScrollIntoView(target, { block: 'start' }, frames)
    frames.tick()
    smoothScrollIntoView(target, { block: 'start' }, frames)
    frames.tick(40)
    expect(container.scrollTop).toBe(480)
  })

  it('retargets an ongoing scroll to the nearest position that shows the target', () => {
    const frames = manualFrames()
    const { container, target } = layout(1000)
    smoothScrollTo(container, 800, frames)
    frames.tick()
    smoothScrollIntoView(target, { block: 'nearest' }, frames)
    frames.tick(40)
    expect(container.scrollTop).toBe(440)
  })

  it('keeps a visible target in view if an ongoing scroll would hide it', () => {
    const frames = manualFrames()
    const { container, target } = layout()
    smoothScrollTo(container, 800, frames)
    frames.tick()
    const visiblePosition = container.scrollTop
    smoothScrollIntoView(target, { block: 'nearest' }, frames)
    frames.tick(40)
    expect(container.scrollTop).toBe(visiblePosition)
  })

  it('lets an ongoing scroll finish if it keeps the target visible', () => {
    const frames = manualFrames()
    const { container, target } = layout()
    smoothScrollTo(container, 400, frames)
    frames.tick()
    smoothScrollIntoView(target, { block: 'nearest' }, frames)
    frames.tick(40)
    expect(container.scrollTop).toBe(400)
  })
})

describe('the window wheel listener', () => {
  function fakeWindow() {
    const listeners = {}
    return {
      listeners,
      innerHeight: 800,
      document: { scrollingElement: null, defaultView: null },
      addEventListener: (name, listener) => (listeners[name] = listener),
      removeEventListener: (name) => delete listeners[name]
    }
  }

  it('leaves handled wheels and zooming alone, and jumps directly when turned off', () => {
    const win = fakeWindow()
    const frames = manualFrames()
    const remove = installSmoothWheel(win, frames)
    const preventDefault = vi.fn()
    const base = { deltaMode: 0, deltaX: 0, deltaY: 100, wheelDeltaY: -120, preventDefault }
    win.listeners.wheel({ ...base, defaultPrevented: true, target: null })
    win.listeners.wheel({ ...base, ctrlKey: true, target: null })
    expect(preventDefault).not.toHaveBeenCalled()

    setSmoothScrollEnabled(false)
    win.listeners.wheel({ ...base, target: null })
    expect(preventDefault).not.toHaveBeenCalled()
    const element = scroller()
    smoothScrollTo(element, 300, frames)
    expect(element.scrollTop).toBe(300)
    remove()
    expect(win.listeners.wheel).toBeUndefined()
  })
})
