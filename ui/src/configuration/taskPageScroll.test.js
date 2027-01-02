import { afterEach, describe, expect, it, vi } from 'vitest'
import { useTaskPageScroll } from './taskPageScroll'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('scrolling the configuration pages to an entry', () => {
  function layout() {
    let resized
    const disconnect = vi.fn()
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback) {
          resized = callback
        }
        observe() {}
        disconnect() {
          disconnect()
        }
      }
    )
    const element = { scrollTop: 0, firstElementChild: {}, style: { overflowAnchor: '' } }
    const scroll = useTaskPageScroll({ scroller: { value: element } })
    return { element, scroll, disconnect, resized: () => resized() }
  }

  function editingLayout() {
    const state = layout()
    const { element, scroll } = state
    const focus = {}
    Object.assign(element, {
      clientWidth: 820,
      clientHeight: 500,
      scrollTop: 440,
      ownerDocument: { activeElement: focus },
      getBoundingClientRect: () => ({ top: 90, height: element.clientHeight * 2 })
    })
    const section = { offsetTop: 400, querySelector: () => ({ offsetHeight: 68 }) }
    const field = {
      offsetHeight: 40,
      closest: () => section,
      contains: (node) => node === focus,
      getBoundingClientRect: () => ({ top: 90 + (section.offsetTop + 280 - element.scrollTop) * 2 })
    }
    vi.stubGlobal('getComputedStyle', () => ({ position: 'sticky' }))
    const target = { closest: () => field }
    scroll.interrupt({ type: 'pointerdown', target })
    return { ...state, section, target }
  }

  it('keeps the current offset on resize and centers the field only if it no longer fits', () => {
    const { element, section, scroll, target, resized, disconnect } = editingLayout()
    scroll.interrupt({ type: 'keydown', target })
    expect(disconnect).not.toHaveBeenCalled()
    section.offsetTop = 800
    resized()
    expect(element.scrollTop).toBe(440)
    element.clientWidth = 580
    scroll.realign()
    expect(element.scrollTop).toBe(840)
    element.clientHeight = 260
    section.offsetTop = 900
    resized()
    // 控件中心在内容坐标 1200，吸顶标题下方的可见区域中心在视口坐标 164。
    expect(element.scrollTop).toBe(1036)
    scroll.interrupt({ type: 'wheel' })
    section.offsetTop = 1000
    resized()
    expect(element.scrollTop).toBe(1036)
  })

  it('keeps a tapped field visible on rotation when the initial resize notification precedes focus', () => {
    const { element, section, resized } = editingLayout()
    const input = element.ownerDocument.activeElement
    element.ownerDocument.activeElement = null
    resized()
    element.ownerDocument.activeElement = input
    element.clientWidth = 580
    section.offsetTop = 800
    resized()
    expect(element.scrollTop).toBe(840)
  })

  it('realigns the field on repeated column resizes but ignores late content at the same size', () => {
    const { element, section, scroll, resized } = editingLayout()
    element.clientWidth = 580
    section.offsetTop = 800
    resized()
    expect(element.scrollTop).toBe(840)
    section.offsetTop += 370
    resized()
    scroll.realign()
    expect(element.scrollTop).toBe(840)
    element.clientWidth = 540
    resized()
    expect(element.scrollTop).toBe(1210)
    section.offsetTop += 160
    scroll.realign()
    expect(element.scrollTop).toBe(1210)
  })

  it('releases a running jump when the destination disappears without scrolling to zero', () => {
    const { element, scroll } = layout()
    const frames = []
    vi.stubGlobal('requestAnimationFrame', (callback) => frames.push(callback))
    vi.stubGlobal('cancelAnimationFrame', vi.fn())
    vi.stubGlobal('performance', { now: () => 0 })
    const done = vi.fn()
    element.scrollTop = 300
    let top = 960
    scroll.scrollTo(() => top, { done })
    frames.shift()(100)
    const reached = element.scrollTop
    top = null
    frames.shift()(150)
    expect(element.scrollTop).toBe(reached)
    expect(done).toHaveBeenCalledExactlyOnceWith(true)
    expect(frames).toHaveLength(0)
  })

  it('leaves the current position alone when the entry is already missing', () => {
    const { element, scroll } = layout()
    element.scrollTop = 290
    const done = vi.fn()
    scroll.scrollTo(() => null, { smooth: false, done })
    expect(element.scrollTop).toBe(290)
    expect(done).toHaveBeenCalledExactlyOnceWith(true)
  })

  it('uses the chosen section as the only scroll anchor until the reader takes over', () => {
    const { element, scroll, resized } = layout()
    let top = 400
    scroll.scrollTo(() => top, { smooth: false })
    expect(element.style.overflowAnchor).toBe('none')
    top = 540
    resized()
    expect(element.scrollTop).toBe(540)
    scroll.interrupt({ type: 'wheel' })
    expect(element.style.overflowAnchor).toBe('')
  })

  it('restores the original anchor setting on every exit from navigation', () => {
    const { element, scroll, resized } = layout()
    element.style.overflowAnchor = 'auto'
    let top = 320
    scroll.scrollTo(() => top, { smooth: false })
    top = null
    resized()
    expect(element.style.overflowAnchor).toBe('auto')
    scroll.scrollTo(() => 630, { smooth: false })
    scroll.scrollTo(() => 840, { smooth: false })
    expect(element.style.overflowAnchor).toBe('none')
    scroll.dispose()
    expect(element.style.overflowAnchor).toBe('auto')
  })

  it('keeps independent browser scrolling when an earlier editor grows at the same time', () => {
    const { element, scroll, resized, disconnect } = layout()
    let top = 400
    scroll.scrollTo(() => top, { smooth: false })
    element.scrollTop = 620
    top = 490
    resized()
    expect(element.scrollTop).toBe(620)
    expect(element.style.overflowAnchor).toBe('')
    expect(disconnect).toHaveBeenCalledOnce()
  })

  it.each(['blur', 'scroll', 'wheel', 'dispose'])(
    'does not pull the reader back to a previous field after %s',
    (action) => {
      const { element, section, scroll, resized } = editingLayout()
      if (action === 'blur') element.ownerDocument.activeElement = null
      if (action === 'wheel') scroll.interrupt({ type: 'wheel' })
      if (action === 'dispose') scroll.dispose()
      if (action === 'scroll') {
        element.scrollTop = 480
        scroll.realign()
      }
      element.clientWidth = 540
      section.offsetTop = 1100
      resized()
      expect(element.scrollTop).toBe(action === 'scroll' ? 480 : 440)
    }
  )

  it('uses all of a short column and releases the resized field when focus moves away', () => {
    const { element, section, resized } = editingLayout()
    vi.stubGlobal('getComputedStyle', () => ({ position: 'static' }))
    element.clientHeight = 120
    element.clientWidth = 390
    section.offsetTop = 720
    resized()
    expect(element.scrollTop).toBe(960)
    element.ownerDocument.activeElement = null
    section.offsetTop = 1000
    resized()
    expect(element.scrollTop).toBe(960)
  })

  it('keeps a deep link on its entry when an earlier editor loads after the jump', () => {
    const { element, scroll, resized, disconnect } = layout()
    let top = 400
    const done = vi.fn()
    scroll.scrollTo(() => top, { smooth: false, done })
    top = 620
    resized()
    expect(element.scrollTop).toBe(620)
    top = 560
    scroll.realign()
    expect(element.scrollTop).toBe(560)
    expect(done).toHaveBeenCalledExactlyOnceWith(false)
    scroll.interrupt({ type: 'wheel' })
    expect(disconnect).toHaveBeenCalledOnce()
    element.scrollTop = 795
    top = 900
    resized()
    expect(element.scrollTop).toBe(795)
  })

  it('lets browser scrolling, the next destination and disposal release the old position', () => {
    const { element, scroll, resized, disconnect } = layout()
    scroll.scrollTo(() => 320, { smooth: false })
    element.scrollTop = 470
    scroll.realign()
    expect(element.scrollTop).toBe(470)
    expect(disconnect).toHaveBeenCalledTimes(1)
    scroll.scrollTo(() => 570, { smooth: false })
    let top = 810
    scroll.scrollTo(() => top, { smooth: false })
    expect(disconnect).toHaveBeenCalledTimes(2)
    scroll.dispose()
    top = 1300
    resized()
    expect(element.scrollTop).toBe(810)
    expect(disconnect).toHaveBeenCalledTimes(3)
  })

  it('jumps straight to the target without animation frames', () => {
    const element = { scrollTop: 0 }
    const scroll = useTaskPageScroll({ scroller: { value: element } })
    const done = vi.fn()
    scroll.scrollTo(() => 1200, { done })
    expect(element.scrollTop).toBe(1200)
    expect(done).toHaveBeenCalledWith(false)
  })

  it('follows a target that moves while content above it loads', () => {
    const frames = []
    vi.stubGlobal('requestAnimationFrame', (callback) => frames.push(callback))
    vi.stubGlobal('cancelAnimationFrame', vi.fn())
    vi.stubGlobal('performance', { now: () => 0 })
    const element = { scrollTop: 0 }
    const scroll = useTaskPageScroll({ scroller: { value: element } })
    let target = 1000
    const done = vi.fn()
    scroll.scrollTo(() => target, { done })
    frames.shift()(100)
    expect(element.scrollTop).toBeGreaterThan(0)
    // 途中上方的内容加载、变高，目标随之下移，最后仍停在新的位置。
    target = 1500
    frames.shift()(10000)
    expect(element.scrollTop).toBe(1500)
    expect(done).toHaveBeenCalledWith(false)
  })

  it('stops when the reader takes over and reports the interruption', () => {
    const frames = []
    vi.stubGlobal('requestAnimationFrame', (callback) => frames.push(callback))
    vi.stubGlobal('cancelAnimationFrame', vi.fn())
    vi.stubGlobal('performance', { now: () => 0 })
    const element = { scrollTop: 0 }
    const scroll = useTaskPageScroll({ scroller: { value: element } })
    const done = vi.fn()
    scroll.scrollTo(() => 1000, { done })
    scroll.interrupt()
    expect(done).toHaveBeenCalledWith(true)
    scroll.dispose()
  })
})
