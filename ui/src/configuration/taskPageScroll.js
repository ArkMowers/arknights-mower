// 任务配置和设置的连续页面：点击导航、打开地址或返回页面时，把页面滚到某一项的开头。
// 滚轮、触控板、滚动条、键盘和触屏都保留原生滚动，滚轮由全局的平滑滚动（utils/smoothScroll.js）
// 处理；这里自己滚动前先停下它，期间用户点击或按键时停下这里的滚动，交还给浏览器。
import { smoothScrollEnabled, stopSmoothScroll } from '@/utils/smoothScroll'
import { elementTop } from './searchFocus'

// 窗口很矮时标题随内容滚走，定位和判断当前分类都不再为它留空。
export function stickyHeaderHeight(section) {
  const heading = section?.querySelector?.('.task-page-header, .settings-category-header')
  if (!heading || globalThis.getComputedStyle?.(heading).position === 'static') return 0
  return heading.offsetHeight
}

export function useTaskPageScroll({ scroller }) {
  let frame = 0
  let completion
  let stopObserving
  let realign
  let editing

  function release() {
    stopObserving?.()
    stopObserving = undefined
    realign = undefined
    editing = undefined
  }

  // 上方的异步编辑器可能在定位结束后才撑开。只在目标移动时跟随，读者接管后立即解除。
  function followLayout(element, target) {
    if (!globalThis.ResizeObserver || !element.firstElementChild) return
    let top = target()
    if (top == null) return
    let position = element.scrollTop
    realign = () => {
      const next = target()
      // 浏览器查找或辅助技术已把视口移到别处时，即使布局同时变化也交还滚动权。
      const moved = Math.abs(element.scrollTop - position) > 1
      if (next == null || (moved && Math.abs(element.scrollTop - next) > 1)) {
        release()
        return
      }
      if (Math.abs(next - top) >= 1) {
        top = next
        element.scrollTop = next
        position = element.scrollTop
      }
    }
    // 跨过布局断点时，浏览器可能按另一行调整滚动位置，导致当前分类跳到上一项。
    // 导航期间由目标位置负责对齐，读者接管后恢复浏览器的滚动锚定。
    const anchor = element.style.overflowAnchor
    element.style.overflowAnchor = 'none'
    const observer = new ResizeObserver(() => realign?.())
    observer.observe(element.firstElementChild)
    stopObserving = () => {
      observer.disconnect()
      element.style.overflowAnchor = anchor
    }
  }

  function finish(interrupted) {
    if (interrupted) release()
    if (frame) globalThis.cancelAnimationFrame?.(frame)
    frame = 0
    const done = completion
    completion = undefined
    done?.(interrupted)
  }

  // 滚动到 target() 给出的位置；每一帧重新读取目标，途中有内容加载、展开或收起时仍然停在开头。
  function scrollTo(target, { smooth = true, done } = {}) {
    finish(true)
    const element = scroller.value
    if (!element) {
      done?.(true)
      return
    }
    stopSmoothScroll(element)
    completion = (interrupted) => {
      if (!interrupted) followLayout(element, target)
      done?.(interrupted)
    }
    const start = element.scrollTop
    const first = target()
    if (first == null) {
      finish(true)
      return
    }
    if (Math.abs(first - start) < 1) {
      finish(false)
      return
    }
    if (!smooth || !smoothScrollEnabled() || !globalThis.requestAnimationFrame) {
      element.scrollTop = first
      finish(false)
      return
    }
    // 与滚轮的平滑滚动同样干脆：近处约 0.2 秒，远处最多 0.4 秒。
    const duration = Math.min(400, 180 + Math.abs(first - start) * 0.12)
    const began = performance.now()
    const step = (now) => {
      const next = target()
      if (next == null) {
        finish(true)
        return
      }
      const progress = Math.min(1, (now - began) / duration)
      const eased = 1 - (1 - progress) ** 4
      element.scrollTop = start + (next - start) * eased
      if (progress < 1) {
        frame = requestAnimationFrame(step)
      } else {
        frame = 0
        finish(false)
      }
    }
    frame = requestAnimationFrame(step)
  }

  // 编辑时只观察滚动区的可见尺寸。调整窗口或缩放后仍可能继续编辑，
  // 此时上方的内容变高不应像导航跳转那样带动滚动。
  function followField(element, field) {
    const section = field.closest('[data-settings-section], [data-task-page]')
    if (!section || !globalThis.ResizeObserver) return
    let width = element.clientWidth
    let height = element.clientHeight
    let position = element.scrollTop
    const offset = Math.max(0, position - section.offsetTop)
    const fieldTop = (focus) => {
      const header = stickyHeaderHeight(section)
      const room = element.clientHeight - header
      const target = field.offsetHeight > room ? focus : field
      const top = elementTop(element, target)
      const previous = section.offsetTop + offset
      // 能沿用原来的阅读位置就不再移动。放不下时将控件移到吸顶标题下方的可见区域中间。
      if (
        top >= previous + header + 8 &&
        top + target.offsetHeight <= previous + element.clientHeight - 8
      )
        return previous
      const inset = Math.max(0, (room - target.offsetHeight) / 2)
      return Math.max(section.offsetTop, top - header - inset)
    }
    editing = field
    realign = () => {
      // 触屏点按时，ResizeObserver 的首次通知可能早于输入框获焦。尺寸变化时才检查焦点。
      if (element.clientWidth === width && element.clientHeight === height) {
        if (Math.abs(element.scrollTop - position) > 1) release()
        return
      }
      const focus = element.ownerDocument.activeElement
      if (!field.contains(focus)) {
        release()
        return
      }
      width = element.clientWidth
      height = element.clientHeight
      element.scrollTop = fieldTop(focus)
      position = element.scrollTop
    }
    const observer = new ResizeObserver(() => realign?.())
    observer.observe(element)
    stopObserving = () => observer.disconnect()
  }

  // 拖动滚动条、点击或按键时停止正在进行的滚动，交给浏览器自己滚动。
  function interrupt(event) {
    const element = scroller.value
    // 连续滚轮事件由全局滚动处理器累加，不能在每一格之间清空它的目标。
    if (element && event?.type !== 'wheel') stopSmoothScroll(element)
    const field =
      event?.type === 'keydown' || event?.type === 'pointerdown'
        ? event.target?.closest?.('.settings-row-control, .task-field-control')
        : null
    if (field && field === editing) return
    finish(true)
    if (element && field) followField(element, field)
  }

  function dispose() {
    finish(true)
  }

  // 滚动回调可能先于 ResizeObserver 到达，读取当前项之前先校准一次。
  return { scrollTo, interrupt, dispose, realign: () => realign?.() }
}
