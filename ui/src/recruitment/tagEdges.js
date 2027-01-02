// 标签会随容器、字体和内容换行。每行首枚左边齐平，右边保留斜切。
function alignRows(container) {
  let top
  for (const child of container.children) {
    const next = child.offsetTop
    child.toggleAttribute('data-row-start', next !== top)
    top = next
  }
}
const observers = new WeakMap()
export const vTagEdges = {
  mounted(container) {
    const observer = new ResizeObserver(() => alignRows(container))
    observers.set(container, observer)
    observer.observe(container)
    alignRows(container)
  },
  updated(container, { value, oldValue }) {
    if (value !== oldValue) alignRows(container)
  },
  unmounted(container) {
    observers.get(container)?.disconnect()
    observers.delete(container)
  }
}
