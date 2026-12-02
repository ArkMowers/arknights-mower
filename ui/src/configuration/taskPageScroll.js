// 任务配置和设置的连续页面：点击导航、打开地址或返回页面时，把页面滚到某一项的开头。
// 滚轮、触控板、滚动条、键盘和触屏都保留原生滚动，滚轮由全局的平滑滚动（utils/smoothScroll.js）
// 处理；这里自己滚动前先停下它，期间用户点击或按键时停下这里的滚动，交还给浏览器。
import { smoothScrollEnabled, stopSmoothScroll } from '@/utils/smoothScroll'

export function useTaskPageScroll({ scroller }) {
  let frame = 0
  let completion

  function finish(interrupted) {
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
    const start = element.scrollTop
    const first = target()
    if (Math.abs(first - start) < 1) {
      done?.(false)
      return
    }
    if (!smooth || !smoothScrollEnabled() || !globalThis.requestAnimationFrame) {
      element.scrollTop = first
      done?.(false)
      return
    }
    // 与滚轮的平滑滚动同样干脆：近处约 0.2 秒，远处最多 0.4 秒。
    const duration = Math.min(400, 180 + Math.abs(first - start) * 0.12)
    const began = performance.now()
    completion = done
    const step = (now) => {
      const progress = Math.min(1, (now - began) / duration)
      const eased = 1 - (1 - progress) ** 4
      element.scrollTop = start + (target() - start) * eased
      if (progress < 1) {
        frame = requestAnimationFrame(step)
      } else {
        frame = 0
        finish(false)
      }
    }
    frame = requestAnimationFrame(step)
  }

  // 拖动滚动条、点击或按键时停止正在进行的滚动，交给浏览器自己滚动。
  function interrupt() {
    finish(true)
    if (scroller.value) stopSmoothScroll(scroller.value)
  }

  function dispose() {
    finish(true)
  }

  return { scrollTo, interrupt, dispose }
}
