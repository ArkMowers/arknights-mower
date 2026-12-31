import { computed, nextTick, onScopeDispose, ref, watch } from 'vue'
import { smoothScrollEnabled, wheelPixels } from '../utils/smoothScroll'
import { officeTransition, reducedMotion, translateOffice } from './officeTransition'

const clamp = (value, min, max) => Math.min(max, Math.max(min, value))

export function useOfficePager(root, pages) {
  const transition = officeTransition()
  const visible = ref(false),
    opened = ref(false),
    position = ref(0)
  const last = computed(() => Math.max(0, pages.value.length - 1))
  const current = computed(() => clamp(Math.round(position.value), 0, last.value))
  const selected = computed(() => pages.value[current.value])
  const railPosition = computed(() => {
    const index = Math.floor(position.value)
    const low = pages.value[index]?.index ?? 0
    return low + (position.value - index) * ((pages.value[index + 1]?.index ?? low) - low)
  })
  const near = ref(false),
    moving = ref(false),
    peek = ref(false)
  const find = (selector) => root.value?.querySelector(selector)
  let timer,
    frame,
    drag,
    opener,
    rebound,
    blocked = false,
    target = null
  let lastWheel = -Infinity,
    total = 0,
    latched = false
  function showRail() {
    clearTimeout(timer)
    moving.value = true
    timer = setTimeout(() => (moving.value = false), 1020)
  }
  function stop() {
    if (frame) cancelAnimationFrame(frame)
    frame = null
    target = null
  }
  function clear() {
    stop()
    clearTimeout(timer)
    near.value = peek.value = moving.value = false
    drag = null
    rebound?.cancel()
    lastWheel = -Infinity
    const layer = find('.oi-inside')
    if (layer) layer.style.transform = ''
  }
  function reset() {
    clear()
    transition.cancel()
    find('.oi-list')?.classList.remove('oc-settling')
    opened.value = visible.value = false
    position.value = 0
  }
  onScopeDispose(reset)
  // 刷新排班时保留正在看的明细，来源消失时再退回概览。
  watch(
    () => pages.value.map((page) => page.key).join(','),
    (keys, old) => {
      if (!visible.value) return
      const key = old.split(',')[Math.round(position.value)]
      const index = pages.value.findIndex((page) => page.key === key)
      if (index < 0 || !opened.value) {
        reset()
        return
      }
      clear()
      transition.cancel()
      position.value = index
    }
  )
  function go(index) {
    if (!opened.value) return
    stop()
    showRail()
    const start = position.value
    const end = clamp(index, 0, last.value)
    const distance = end - start
    if (reducedMotion() || !smoothScrollEnabled() || Math.abs(distance) < 0.001) {
      position.value = end
      return
    }
    const origin = performance.now(),
      duration = 390 * clamp(Math.abs(distance), 0.58, 1.33)
    target = end
    function tick(now) {
      const t = clamp((now - origin) / duration, 0, 1)
      if (t >= 1) {
        position.value = end
        stop()
        return
      }
      position.value = start + distance * (1 - (1 - t) ** 3 * (1 + 1.7 * t))
      frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
  }
  const firstPage = (index) => pages.value.findIndex((page) => page.index === index)
  async function open(index, source) {
    const page = firstPage(index)
    if (page < 0) return
    if (opened.value) {
      if (selected.value.index === index) close()
      else go(page)
      return
    }
    clear()
    transition.cancel()
    opener = source
    position.value = page
    visible.value = opened.value = true
    await nextTick()
    if (!opened.value || !root.value) return
    find('.oi-inside-head').focus({ preventScroll: true })
    transition.exchange(root.value, index, page, true)
  }
  function close(exit = null) {
    if (!opened.value) return
    const index = selected.value.index
    const row = find('.oi-list').children[index]
    const destination = index === 0 && opener?.classList.contains('operator') ? opener : row
    clear()
    position.value = current.value
    opened.value = false
    transition.exchange(root.value, index, current.value, false, exit, () => {
      visible.value = false
      if (!row.parentElement?.matches(':hover')) resumeHover()
    })
    nextTick(() => {
      if (!opened.value) destination.focus({ preventScroll: true })
    })
  }
  function resumeHover() {
    if (!visible.value) find('.oi-list')?.classList.remove('oc-settling')
  }
  function keydown(event) {
    if (!opened.value || event.ctrlKey || event.altKey || event.metaKey) return
    const start = target ?? current.value
    const next = {
      ArrowUp: start - 1,
      PageUp: start - 1,
      ArrowDown: start + 1,
      PageDown: start + 1,
      Home: 0,
      End: last.value
    }[event.key]
    if (event.key !== 'Escape' && next === undefined) return
    event.preventDefault()
    event.stopPropagation()
    if (event.key === 'Escape') close()
    else {
      go(next)
      if (event.target.closest('.oc-rail')) {
        const item = pages.value[clamp(next, 0, last.value)]
        find('.oc-rail').children[item.index].focus({ preventScroll: true })
      }
    }
  }
  function jump(event, index) {
    if (event.detail && event.pointerType === 'touch') {
      const rail = event.currentTarget.parentElement
      const rect = rail.getBoundingClientRect()
      const count = rail.querySelectorAll('button').length
      const pitch =
        rect.height / count - parseFloat(getComputedStyle(rail).getPropertyValue('--oc-lift'))
      index = clamp(
        Math.round((event.clientY - rect.top - rect.height / 2) / pitch + (count - 1) / 2),
        0,
        count - 1
      )
    }
    go(firstPage(index))
  }
  function wheel(e) {
    if (
      !opened.value ||
      drag ||
      e.ctrlKey ||
      e.metaKey ||
      Math.abs(e.deltaX) > Math.abs(e.deltaY) ||
      !e.deltaY
    )
      return
    e.preventDefault()
    if (!e.target.closest('.oc-rail') && find('.oc-rail')?.contains(document.activeElement)) {
      find('.oi-inside-head').focus({ preventScroll: true })
    }
    const now = performance.now(),
      dir = Math.sign(e.deltaY),
      gap = now - lastWheel
    const step = wheelPixels(e, e.currentTarget.clientHeight)
    if (gap > 140 || dir !== Math.sign(total) || (gap > 64 && Math.abs(step) >= 70)) {
      total = 0
      latched = false
    }
    lastWheel = now
    const from = target ?? current.value
    const edge = from + dir < 0 || from + dir > last.value
    if (latched) return
    total += step
    if (Math.abs(total) < (edge ? 38 : 12)) return
    latched = true
    if (edge) {
      if (!frame) close()
    } else go(from + dir)
  }

  function down(e) {
    if (!e.isPrimary || e.button !== 0 || !opened.value) return
    blocked = false
    if (e.pointerType === 'touch' && !e.target.closest('.oi-inside-head')) showRail()
    e.target.setPointerCapture(e.pointerId)
    drag = {
      id: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      offset: 0,
      at: performance.now(),
      axis: null,
      speed: 0,
      distance: 0
    }
  }
  function move(e) {
    if (!drag && e.pointerType === 'mouse' && opened.value) {
      const box = find('.oi-pages').getBoundingClientRect()
      near.value = e.clientY >= box.top && box.right - e.clientX < 64
    }
    if (!drag || e.pointerId !== drag.id) return
    const dx = e.clientX - drag.x,
      dy = e.clientY - drag.y
    const layer = e.currentTarget
    if (!drag.axis) {
      if (Math.max(Math.abs(dy), Math.abs(dx)) < 5) return
      drag.axis = Math.abs(dx) > Math.abs(dy) * 1.15 ? 'x' : 'y'
      blocked = true
      layer.setPointerCapture(e.pointerId)
      peek.value = near.value = false
      rebound?.cancel()
      stop()
      drag.start = position.value
      drag.from = current.value
      drag.height = find('.oi-pages').clientHeight
    }
    const horizontal = drag.axis === 'x'
    const distance = horizontal ? dx : dy
    const now = performance.now()
    drag.speed =
      (0.63 * (distance - drag.distance)) / Math.max(5, now - drag.at) + 0.37 * drag.speed
    drag.distance = distance
    drag.at = now
    const extent = horizontal ? layer.offsetWidth : layer.offsetHeight
    const outward = horizontal
      ? dx > 0
      : (drag.from === 0 && dy > 0) || (drag.from === last.value && dy < 0)
    if (!horizontal && !outward) showRail()
    drag.offset =
      outward && !reducedMotion()
        ? clamp((distance * 0.96) / (1 + (Math.abs(distance) / extent) * 0.22), -extent, extent)
        : 0
    layer.style.transform = drag.offset ? translateOffice(drag.axis, drag.offset) : ''
    if (!horizontal && !reducedMotion()) {
      position.value = outward
        ? drag.from
        : clamp(
            drag.start - dy / drag.height,
            Math.max(0, drag.from - 1),
            Math.min(last.value, drag.from + 1)
          )
    }
  }
  function release(e) {
    if (!drag || drag.id !== e.pointerId) return
    const g = drag
    drag = null
    if (!g.axis) return
    const layer = e.currentTarget
    const horizontal = g.axis === 'x',
      sign = Math.sign(g.distance)
    const velocity = performance.now() - g.at < 80 ? g.speed : 0
    const threshold = horizontal
      ? Math.min(90, layer.offsetWidth * 0.23)
      : layer.offsetHeight * 0.27
    const dist = Math.abs(g.distance)
    const outward = horizontal ? sign > 0 : g.from - sign < 0 || g.from - sign > last.value
    if (
      e.type === 'pointerup' &&
      outward &&
      velocity * sign > -0.34 &&
      (dist >= threshold || (dist >= (horizontal ? 33 : 24) && velocity * sign > 0.55))
    ) {
      close({ axis: g.axis, offset: g.offset, sign })
      return
    }
    layer.style.transform = ''
    if (g.offset)
      rebound = layer.animate?.(
        [{ transform: translateOffice(g.axis, g.offset) }, { transform: 'none' }],
        { duration: 235, easing: 'cubic-bezier(.15,.8,.23,1)' }
      )
    const advance =
      !horizontal &&
      e.type === 'pointerup' &&
      (dist > g.height * 0.22 || (dist > 11 && Math.abs(velocity) > 0.32))
    go(g.from - (advance ? sign : 0))
  }
  function touchMove(e) {
    if (drag?.axis && e.touches.length === 1 && e.cancelable) e.preventDefault()
  }
  function suppressClick(e) {
    if (blocked && e.detail) {
      e.preventDefault()
      e.stopImmediatePropagation()
      blocked = false
    }
  }
  return {
    opened,
    visible,
    position,
    current,
    selected,
    railPosition,
    near,
    moving,
    peek,
    open,
    close,
    jump,
    keydown,
    wheel,
    down,
    move,
    release,
    touchMove,
    suppressClick,
    resumeHover
  }
}
