import { onScopeDispose, ref } from 'vue'

// 界面当前显示的主题，跟随根元素的 data-mower-theme（由 App.vue 写入）。只需要读取主题的
// 页面（例如图表的悬停卡片配色）用它，不必为此引入配置仓库及其自动保存。
export function useDocumentTheme() {
  const root = globalThis.document?.documentElement
  const read = () => (root?.dataset?.mowerTheme === 'dark' ? 'dark' : 'light')
  const theme = ref(read())
  if (root && typeof globalThis.MutationObserver === 'function') {
    const observer = new globalThis.MutationObserver(() => {
      theme.value = read()
    })
    observer.observe(root, { attributes: true, attributeFilter: ['data-mower-theme'] })
    onScopeDispose(() => observer.disconnect())
  }
  return theme
}
