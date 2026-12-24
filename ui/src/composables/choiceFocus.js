import { nextTick, ref, watch } from 'vue'

// 禁用原生控件会让焦点回到页面。保存期间由外层接住焦点，用户离开后不再取回。
export function useChoiceFocus(props) {
  const root = ref(null)
  watch(
    () => props.busy && props.disabled,
    async (pending) => {
      const group = root.value
      if (!group) return
      if (pending) {
        if (group.contains(group.ownerDocument.activeElement)) group.focus({ preventScroll: true })
        return
      }
      // 等待保存结果更新选中项。失败时，键盘也应回到原来的选项。
      await nextTick()
      if (group !== group.ownerDocument.activeElement) return
      group
        .querySelector('select:enabled, button:enabled[tabindex="0"]')
        ?.focus({ preventScroll: true })
    }
  )
  return root
}
