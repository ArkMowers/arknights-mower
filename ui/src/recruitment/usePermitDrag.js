import { ref, nextTick, onMounted, onBeforeUnmount } from 'vue'

// 短按进入选位，长按后才跟随指针。取消或失焦不能留下选位状态。
export function usePermitDrag(onDrop, board, root) {
  const mode = ref(null),
    held = ref(false),
    ghost = ref(null)
  let press,
    timer,
    ignoreClick = false
  function clear() {
    clearTimeout(timer)
    press = null
    held.value = false
    ghost.value = null
    mode.value = null
  }
  function begin(e, action) {
    if (!e.isPrimary || e.button !== 0 || press) return
    ignoreClick = false
    const { clientX: x, clientY: y, pointerId: id, currentTarget: button } = e
    press = { x, y, id }
    button.setPointerCapture(id)
    timer = setTimeout(() => {
      if (button.disabled) return cancel()
      mode.value = action
      held.value = true
    }, 330)
  }
  function move(e) {
    if (!press || press.id !== e.pointerId) return
    const { clientX: x, clientY: y } = e
    if (!ghost.value && Math.hypot(x - press.x, y - press.y) < 8) return
    if (!held.value) {
      ignoreClick = true
      clear()
      return
    }
    const slot = document.elementFromPoint(x, y)?.closest('[data-target]')?.dataset.target
    ghost.value = { x, y, slot: Number(slot) }
  }
  function end(e) {
    if (!press || press.id !== e.pointerId) return
    if (held.value) {
      move(e)
      const slot = ghost.value?.slot
      ignoreClick = true
      if (slot) onDrop(slot)
      clear()
    } else {
      clearTimeout(timer)
      press = null
    }
  }
  function click(e, action) {
    if (ignoreClick && e.detail !== 0) return
    mode.value = mode.value === action ? null : action
    if (mode.value && e.detail === 0)
      nextTick(() => board.value?.querySelector('[data-target]')?.focus({ preventScroll: true }))
  }
  function cancel() {
    if (press) ignoreClick = true
    clear()
  }
  function escape(e) {
    if (e.key !== 'Escape' || (!press && !mode.value)) return
    const source = root.value?.querySelector('[data-permit="' + mode.value + '"]')
    cancel()
    source?.focus({ preventScroll: true })
  }
  function outside(e) {
    if (!mode.value || press) return
    const control = e.target.closest?.('[data-target], [data-permit]')
    if (!control || !root.value?.contains(control)) cancel()
  }
  onMounted(() => {
    window.addEventListener('pointerdown', outside, true)
    window.addEventListener('blur', cancel)
    window.addEventListener('keydown', escape)
  })
  onBeforeUnmount(() => {
    clear()
    window.removeEventListener('pointerdown', outside, true)
    window.removeEventListener('blur', cancel)
    window.removeEventListener('keydown', escape)
  })
  return { mode, held, ghost, begin, move, end, click, cancel }
}
