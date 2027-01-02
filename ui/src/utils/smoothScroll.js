// 平滑滚动：转动鼠标滚轮，或页面自己定位到某处（跳到分组、翻动侧栏、显示详情）时，
// 滚动区域在很短的时间内追上目标位置，开头快、结尾放慢，而不是瞬间跳过去；连续转动滚轮时
// 目标累加，速度自然衔接。触控板本身已有平滑和惯性，触屏、键盘和拖动滚动条保持浏览器原生滚动。
// 设置 → 界面 → 平滑滚动可以关闭，关闭后全部改回立即跳转。系统的“减少动态效果”不关闭它：
// 用户点名要求所有滚动都平滑，而这里的移动很短，只跟随用户自己的操作。
// 自己处理滚轮的组件调用 preventDefault，或在外层写 data-native-wheel，就不经过这里。

// 时间常数：每过 42ms，剩余距离缩小到约 37%；一格滚轮约 0.13 秒走完九成，0.2 秒停稳，跟手不拖沓。
export const SMOOTH_TIME = 42

const PREFERENCE_KEY = 'mower-smooth-scroll'
const animations = new Map()
let enabled = readPreference()

const defaultFrames = {
  request: (callback) => globalThis.requestAnimationFrame(callback),
  cancel: (frame) => globalThis.cancelAnimationFrame(frame)
}

function readPreference() {
  try {
    return globalThis.localStorage?.getItem(PREFERENCE_KEY) !== 'off'
  } catch {
    return true
  }
}

export function smoothScrollEnabled() {
  return enabled
}

// 保存在这台电脑的浏览器中，与窗口主题等本地显示偏好一样不进入配置档案。
export function setSmoothScrollEnabled(value) {
  enabled = Boolean(value)
  try {
    if (enabled) globalThis.localStorage?.removeItem(PREFERENCE_KEY)
    else globalThis.localStorage?.setItem(PREFERENCE_KEY, 'off')
  } catch {
    // 浏览器不允许保存时只在本次打开期间生效。
  }
  if (!enabled) stopAllSmoothScroll()
}

// 滚轮的滚动量换算成像素：按行或按页滚动的鼠标也按实际距离计算。
export function wheelPixels(event, pageHeight) {
  if (event.deltaMode === 1) return event.deltaY * 16
  if (event.deltaMode === 2) return event.deltaY * pageHeight
  return event.deltaY
}

// 是否是鼠标滚轮一格一格的滚动。Chromium 中鼠标滚轮每格的 wheelDeltaY 是 120 的倍数，
// 触控板给出任意的小数值；没有 wheelDeltaY 时按整数且较大的滚动量判断。
export function isMouseWheel(event) {
  if (event.deltaMode === 1 || event.deltaMode === 2) return true
  const legacy = event.wheelDeltaY
  if (typeof legacy === 'number' && legacy !== 0) return legacy % 120 === 0
  return Number.isInteger(event.deltaY) && Math.abs(event.deltaY) >= 50
}

// 经过 elapsed 毫秒后从 position 向 target 靠近到的位置。
export function approach(position, target, elapsed, time = SMOOTH_TIME) {
  return target + (position - target) * Math.exp(-elapsed / time)
}

// 正在平滑滚动的元素最终会停在的位置；没有在滚动时返回 null。
export function pendingScrollTop(element) {
  return animations.get(element)?.target ?? null
}

export function stopSmoothScroll(element) {
  const state = animations.get(element)
  if (!state) return
  state.frames.cancel(state.frame)
  animations.delete(element)
}

export function stopAllSmoothScroll() {
  for (const element of [...animations.keys()]) stopSmoothScroll(element)
}

const maxScroll = (element) => Math.max(0, element.scrollHeight - element.clientHeight)

// 让 element 平滑滚到 top；关闭平滑滚动或没有动画帧时直接跳过去。
function animateTo(element, top, frames) {
  const target = Math.min(Math.max(top, 0), maxScroll(element))
  const state = animations.get(element)
  if (state) {
    state.target = target
    return target
  }
  const canAnimate =
    frames !== defaultFrames || typeof globalThis.requestAnimationFrame === 'function'
  if (!enabled || !canAnimate || Math.abs(target - element.scrollTop) < 1) {
    element.scrollTop = target
    return target
  }
  const next = { target, position: element.scrollTop, time: null, frame: 0, frames }
  animations.set(element, next)
  const step = (now) => {
    if (animations.get(element) !== next) return
    // 期间拖动了滚动条，或页面自己改了位置：停下，交还给浏览器。
    if (Math.abs(element.scrollTop - next.position) > 1.5) {
      animations.delete(element)
      return
    }
    const elapsed = next.time === null ? 16 : Math.min(64, now - next.time)
    next.time = now
    next.position = approach(next.position, next.target, elapsed)
    if (Math.abs(next.target - next.position) < 0.5) {
      element.scrollTop = next.target
      animations.delete(element)
      return
    }
    element.scrollTop = next.position
    next.frame = frames.request(step)
  }
  next.frame = frames.request(step)
  return target
}

// 让 element 平滑滚动 delta 像素；正在滚动时在原来的目标上累加。返回新的目标位置。
export function smoothScrollBy(element, delta, frames = defaultFrames) {
  return animateTo(element, (pendingScrollTop(element) ?? element.scrollTop) + delta, frames)
}

export function smoothScrollTo(element, top, frames = defaultFrames) {
  return animateTo(element, top, frames)
}

function scrollable(node, style) {
  return (
    node.scrollHeight - node.clientHeight > 1 &&
    ['auto', 'scroll', 'overlay'].includes(style.overflowY)
  )
}

// 元素所在的、能上下滚动的区域；找不到时是整个页面。
export function scrollContainerOf(node, doc = globalThis.document) {
  const view = doc?.defaultView ?? globalThis
  for (let item = node?.parentElement; item; item = item.parentElement) {
    if (item === doc?.body || item === doc?.documentElement) break
    if (scrollable(item, view.getComputedStyle(item))) return item
  }
  return doc?.scrollingElement ?? null
}

// 平滑地把 target 滚入它所在的区域：start 让它的顶部对齐区域顶部（计入 scroll-margin-top，
// 例如固定标题下方的留白），nearest 只在它没有完整显示时滚动最少的距离。
export function smoothScrollIntoView(target, { block = 'start' } = {}, frames = defaultFrames) {
  const doc = target?.ownerDocument ?? globalThis.document
  const container = scrollContainerOf(target, doc)
  if (!target || !container) return
  const view = doc.defaultView ?? globalThis
  const margin = Number.parseFloat(view.getComputedStyle(target).scrollMarginTop) || 0
  const box = target.getBoundingClientRect()
  const area =
    container === doc.scrollingElement
      ? { top: 0, bottom: view.innerHeight }
      : container.getBoundingClientRect()
  const current = container.scrollTop
  // 位置换算按屏幕坐标与滚动距离的比例，界面缩放时也准确。
  const ratio = container.clientHeight ? (area.bottom - area.top) / container.clientHeight : 1
  const offset = (box.top - area.top) / (ratio || 1)
  let top = current + offset - margin
  if (block === 'nearest') {
    const height = box.height / (ratio || 1)
    const bottom = current + offset + height - container.clientHeight
    if (current >= bottom && current <= top) {
      const pending = pendingScrollTop(container)
      if (pending !== null && (pending < bottom || pending > top)) stopSmoothScroll(container)
      return
    }
    if (current < bottom && height <= container.clientHeight) top = bottom
  }
  animateTo(container, top, frames)
}

// 滚轮落点向外第一个还能朝这个方向滚动的区域；到头且不再向外传递时返回 null。
// 带滚动吸附的区域交给浏览器处理。
export function scrollTargetFor(target, delta, doc = globalThis.document) {
  const view = doc?.defaultView ?? globalThis
  let node = target?.nodeType === 1 ? target : target?.parentElement
  for (; node && node !== doc?.body && node !== doc?.documentElement; node = node.parentElement) {
    const style = view.getComputedStyle(node)
    if (!scrollable(node, style)) continue
    const top = pendingScrollTop(node) ?? node.scrollTop
    const max = node.scrollHeight - node.clientHeight
    const room = delta > 0 ? top < max - 1 : top > 1
    if (room) return style.scrollSnapType && style.scrollSnapType !== 'none' ? null : node
    if (style.overscrollBehaviorY && style.overscrollBehaviorY !== 'auto') return null
  }
  const root = doc?.scrollingElement
  if (!root) return null
  const top = pendingScrollTop(root) ?? root.scrollTop
  const max = root.scrollHeight - root.clientHeight
  if (max <= 1) return null
  return (delta > 0 ? top < max - 1 : top > 1) ? root : null
}

// 在整个窗口上启用平滑滚轮，返回停用的函数。监听放在窗口的冒泡阶段，
// 组件可以先处理滚轮事件并阻止默认行为。
export function installSmoothWheel(win = globalThis.window, frames = defaultFrames) {
  if (!win?.addEventListener) return () => {}
  const onWheel = (event) => {
    if (!enabled || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey) {
      return
    }
    if (!isMouseWheel(event) || Math.abs(event.deltaX) > Math.abs(event.deltaY)) return
    if (event.target?.closest?.('[data-native-wheel]')) return
    const delta = wheelPixels(event, win.innerHeight)
    if (!delta) return
    const element = scrollTargetFor(event.target, delta, win.document)
    if (!element) return
    event.preventDefault()
    smoothScrollBy(element, delta, frames)
  }
  // 按下鼠标（包括按住滚动条）、触屏或按键时停下，交给浏览器自己滚动。
  const interrupt = () => stopAllSmoothScroll()
  win.addEventListener('wheel', onWheel, { passive: false })
  for (const name of ['pointerdown', 'touchstart', 'keydown']) {
    win.addEventListener(name, interrupt, { capture: true, passive: true })
  }
  return () => {
    win.removeEventListener('wheel', onWheel)
    for (const name of ['pointerdown', 'touchstart', 'keydown']) {
      win.removeEventListener(name, interrupt, { capture: true })
    }
    stopAllSmoothScroll()
  }
}
