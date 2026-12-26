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
  const { top, width } = container.getBoundingClientRect()
  const origin = container.scrollTop
  const zoom = logLayoutZoom(container)
  const elements = rowsOf(container)
  const rows = elements.map((row) => {
    const bounds = row.getBoundingClientRect()
    return { key: keyOf(row), top: bounds.top - top, bottom: bounds.bottom - top }
  })
  return {
    origin,
    zoom,
    rows,
    elements,
    rectWidth: width,
    width: container.clientWidth,
    height: container.scrollHeight
  }
}

// Zoom and scrollTop can round differently. Only use the one-pixel band
// to choose what to remeasure, never as a visibility threshold.
function locateAnchor(container, { origin, zoom, rows, elements }, scrollTop) {
  let delta = (scrollTop - origin) * zoom
  let top
  const first = rows.findIndex((row, index) => {
    const gap = row.bottom - delta
    if (scrollTop === origin || Math.abs(gap) > 1) return gap > 0
    top ??= container.getBoundingClientRect().top
    const bounds = elements[index].getBoundingClientRect()
    delta = row.top - (bounds.top - top)
    return bounds.bottom > top
  })
  return { first, delta }
}

export function captureLogScroll(container, layout = null) {
  if (!container) return null
  const scrollTop = container.scrollTop
  const measured = layout ?? measureLogScroll(container)
  const { rows } = measured
  // Capture the edge now. By the time the fallback list is read, rows
  // may have reflowed or been evicted.
  const { first, delta } = locateAnchor(container, measured, scrollTop)
  let anchors
  return {
    scrollTop,
    atBottom: isLogAtBottom(container),
    get anchors() {
      // Only a restore away from the tail needs the ordered eviction fallbacks.
      if (!anchors) {
        anchors =
          first < 0
            ? []
            : rows.slice(first).map((row) => ({ key: row.key, offset: row.top - delta }))
      }
      return anchors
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
