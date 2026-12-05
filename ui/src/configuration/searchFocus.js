// 搜索结果指向某一项设置时记下要找的文字：页面滚到对应分组后，找到写着这段文字的那一行，
// 滚到这一行并短暂标出。只在应用内点击搜索结果时设置，打开地址或刷新页面时没有。
let pending

export function setSearchFocus(result) {
  pending = result.focus ? { to: result.to, term: result.focus.trim() } : undefined
}

export function takeSearchFocus(to) {
  const term = pending && pending.to === to ? pending.term : ''
  pending = undefined
  return term
}

export function watchSettingsAnchor(root, hash, reveal) {
  let observer
  let timer
  const stop = () => {
    observer?.disconnect()
    clearTimeout(timer)
  }
  const locate = () => {
    const target = root.ownerDocument?.getElementById(hash.slice(1))
    if (!target || !root.contains(target)) return false
    stop()
    reveal(target)
    return true
  }
  if (!locate()) {
    const Observer = root.ownerDocument?.defaultView?.MutationObserver
    if (Observer) {
      observer = new Observer(locate)
      observer.observe(root, { childList: true, subtree: true })
      timer = setTimeout(stop, 3000)
    }
  }
  return stop
}

// 一行设置的名称：自己排版的行用 data-settings-label 写出名称，其余是 SettingsRow 的名称部分。
const rowLabel = (row) =>
  String(
    row.dataset?.settingsLabel ?? row.querySelector?.('.settings-row-label')?.textContent ?? ''
  ).trim()

// 分组中名为 term 的那一行：先找名称完全相同的行，再找名称包含它的行，最后找整行文字包含它的行
// （名称随设置变化的行）；找不到时返回 null。
export function findFocusRow(group, term) {
  if (!group || !term) return null
  const rows = [...(group.querySelectorAll?.('.settings-row') ?? [])]
  return (
    rows.find((row) => rowLabel(row) === term) ??
    rows.find((row) => rowLabel(row).includes(term)) ??
    rows.find((row) => String(row.textContent ?? '').includes(term)) ??
    null
  )
}

// element 的顶部在滚动区域内容中的位置（界面缩放时按显示比例换算）。
export function elementTop(scroller, element) {
  const box = scroller.getBoundingClientRect()
  const scale = scroller.clientHeight ? box.height / scroller.clientHeight : 1
  return scroller.scrollTop + (element.getBoundingClientRect().top - box.top) / (scale || 1)
}

// 打开分组时标出要看的地方：搜索结果指向某一行时标出这一行（淡淡的主题色底，慢慢褪去），
// 否则在整个分组外描一圈。返回应滚到的元素和清除标记的函数。
export function highlightReveal(target, term) {
  const group = target.closest?.('.settings-group') ?? target
  const row = findFocusRow(group, term)
  const element = row ?? group
  const className = row ? 'settings-focus-row' : 'settings-group--revealed'
  element.classList.remove(className)
  void element.offsetWidth
  element.classList.add(className)
  return { scrollTarget: row ?? target, clear: () => element.classList.remove(className) }
}
