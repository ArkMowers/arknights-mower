import { logLayoutZoom } from './logLayout'

const rowsOf = (container) => Array.from(container?.querySelectorAll?.('[data-log-anchor]') ?? [])
const keyOf = (row) => row.getAttribute('data-log-anchor')

export function logScrollEnd(container) {
  return Math.max(0, container.scrollHeight - container.clientHeight)
}

export function isLogAtBottom(container) {
  return logScrollEnd(container) - container.scrollTop <= 3
}

// Keep geometry in the coordinate system of the first read. A scroll moves every
// anchor by the same amount, but inline anchors may overlap or share a line.
export function measureLogScroll(container) {
  const top = container.getBoundingClientRect().top
  const origin = container.scrollTop
  const zoom = logLayoutZoom(container)
  const rows = rowsOf(container).map((row) => {
    const bounds = row.getBoundingClientRect()
    return { key: keyOf(row), top: bounds.top - top, bottom: bounds.bottom - top }
  })
  return { origin, zoom, rows, width: container.clientWidth, height: container.scrollHeight }
}

export function captureLogScroll(container, layout = null) {
  if (!container) return null
  const scrollTop = container.scrollTop
  const { origin, zoom, rows } = layout ?? measureLogScroll(container)
  const delta = (scrollTop - origin) * zoom
  return {
    scrollTop,
    atBottom: isLogAtBottom(container),
    get anchors() {
      // Only a restore away from the tail needs the ordered eviction fallbacks.
      const first = rows.findIndex((row) => row.bottom > delta)
      if (first < 0) return []
      return rows.slice(first).map((row) => ({ key: row.key, offset: row.top - delta }))
    }
  }
}

export function scrollLogToBottom(container) {
  if (!container) return
  const target = logScrollEnd(container)
  if (Math.abs(container.scrollTop - target) > 0.5) container.scrollTop = target
}

export function restoreLogScroll(container, snapshot, autoScroll = true) {
  if (!container || !snapshot) return
  if (autoScroll && snapshot.atBottom) {
    scrollLogToBottom(container)
    return
  }
  const byKey = new Map(rowsOf(container).map((row) => [keyOf(row), row]))
  const anchor = snapshot.anchors.find((entry) => byKey.has(entry.key))
  const top = container.getBoundingClientRect().top
  const target = anchor
    ? container.scrollTop +
      (byKey.get(anchor.key).getBoundingClientRect().top - top - anchor.offset) /
        logLayoutZoom(container)
    : snapshot.scrollTop
  const bounded = Math.min(Math.max(0, target), logScrollEnd(container))
  if (Math.abs(container.scrollTop - bounded) > 0.5) container.scrollTop = bounded
}
