import { effectScope, markRaw, nextTick, reactive } from 'vue'
import { expect, it, vi } from 'vitest'
import { useChoiceFocus } from './choiceFocus'

it.each(['saved', 'rejected', 'moved', 'unfocused'])(
  'keeps keyboard focus with the confirmed choice unless the user moved away (%s)',
  async (outcome) => {
    const props = reactive({ busy: false, disabled: false })
    const before = { focus: vi.fn() }
    const after = { focus: vi.fn() }
    const ownerDocument = { activeElement: outcome === 'unfocused' ? null : before }
    let current = before
    const group = markRaw({
      ownerDocument,
      contains: (el) => el === before,
      focus: () => {
        ownerDocument.activeElement = group
      },
      querySelector: () => current
    })
    const scope = effectScope()
    try {
      const root = scope.run(() => useChoiceFocus(() => props.busy && props.disabled))
      root.value = group
      props.busy = props.disabled = true
      await nextTick()
      expect(ownerDocument.activeElement).toBe(outcome === 'unfocused' ? null : group)
      if (outcome === 'moved') ownerDocument.activeElement = null
      props.busy = props.disabled = false
      await nextTick()
      if (outcome === 'saved') current = after
      await nextTick()
      expect(before.focus).toHaveBeenCalledTimes(outcome === 'rejected' ? 1 : 0)
      expect(after.focus).toHaveBeenCalledTimes(outcome === 'saved' ? 1 : 0)
    } finally {
      scope.stop()
    }
  }
)
