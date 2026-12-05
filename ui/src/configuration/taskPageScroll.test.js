import { afterEach, describe, expect, it, vi } from 'vitest'
import { useTaskPageScroll } from './taskPageScroll'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('scrolling the configuration pages to an entry', () => {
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
