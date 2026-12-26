import { nextTick, onBeforeUnmount, onMounted, onUpdated, ref, watch } from 'vue'
import { logLayoutZoom } from '@/utils/logLayout'
import { groupMeta } from '@/utils/logGroups'
import {
  captureLogScroll,
  isLogAtBottom,
  logScrollEnd,
  measureLogScroll,
  restoreLogScroll,
  scrollLogToBottom
} from '@/utils/logScrolling'

const SCROLL_INPUT_GRACE_MS = 150
const scrollKeys = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '])

export function useLogViewport(root, { autoScroll, renderInputs }) {
  const stickyGroup = ref(null)
  const showJumpToLatest = ref(false)
  let container = null
  let observer = null
  let mutations = null
  let scrollLayout = null
  let lastScroll = -Infinity
  let stickyFrame = null
  let beforeUpdate = null
  let readingPosition = null
  let detailResize = null
  let scrollInputUntil = -Infinity
  let stopScrollbarDrag = null
  let lastLineCount = 0
  let lastLineKey = null
  let disposed = false

  function updateStickyGroup() {
    const top = container?.getBoundingClientRect?.().top ?? 0
    const dividers = container?.querySelectorAll?.('.log-group[data-group]') ?? []
    let current = null
    for (const divider of dividers) {
      const bounds = divider.getBoundingClientRect()
      if (bounds.bottom > top + 1) {
        // 分隔线贴近正文顶部时由它交代分组，避免吸顶提示还在显示上一组。
        if (bounds.top <= top + bounds.height / 2) current = null
        break
      }
      current = divider.getAttribute('data-group')
    }
    stickyGroup.value = current ? (groupMeta(current)?.label ?? null) : null
  }

  function invalidateLayout() {
    scrollLayout = null
  }

  function capturePosition(scrolling = false) {
    if (!scrolling || !mutations) {
      invalidateLayout()
      return captureLogScroll(container)
    }
    const now = performance.now()
    if (
      mutations.takeRecords().length ||
      !scrollLayout ||
      now - lastScroll > SCROLL_INPUT_GRACE_MS ||
      scrollLayout.width !== container.clientWidth ||
      scrollLayout.rectWidth !== container.getBoundingClientRect().width ||
      scrollLayout.height !== container.scrollHeight ||
      scrollLayout.zoom !== logLayoutZoom(container)
    ) {
      scrollLayout = measureLogScroll(container)
    }
    lastScroll = now
    return captureLogScroll(container, scrollLayout)
  }

  function updateJumpVisibility() {
    showJumpToLatest.value = container !== null && !isLogAtBottom(container)
  }

  function noteScrollInput(event) {
    if (event?.type === 'wheel' && (!event.deltaY || event.ctrlKey || event.shiftKey)) return
    if (event?.type === 'keydown' && (event.defaultPrevented || !scrollKeys.has(event.key))) return
    scrollInputUntil = performance.now() + SCROLL_INPUT_GRACE_MS
  }

  function startScrollbarDrag(event) {
    if (event.button !== 0 || !event.target?.closest?.('.n-scrollbar-rail--vertical')) return
    const view = container?.ownerDocument?.defaultView
    if (!view) return
    stopScrollbarDrag?.()
    const finish = () => {
      noteScrollInput()
      stopScrollbarDrag()
    }
    view.addEventListener('mouseup', finish, true)
    view.addEventListener('blur', finish)
    stopScrollbarDrag = () => {
      view.removeEventListener('mouseup', finish, true)
      view.removeEventListener('blur', finish)
      stopScrollbarDrag = null
    }
  }

  function shouldHoldTail(hasNewLines = false) {
    if (!autoScroll() || stopScrollbarDrag || performance.now() <= scrollInputUntil) {
      return false
    }
    if (hasNewLines) {
      return true
    }
    return Boolean((detailResize?.snapshot ?? readingPosition)?.atBottom)
  }

  function captureBeforeLayout(hasNewLines = false) {
    const snapshot = capturePosition()
    if (snapshot && shouldHoldTail(hasNewLines)) snapshot.atBottom = true
    return snapshot
  }

  function restorePosition(snapshot = readingPosition) {
    restoreLogScroll(container, detailResize?.snapshot ?? snapshot, autoScroll())
    if (detailResize) detailResize.scrollTop = container?.scrollTop ?? 0
    else readingPosition = capturePosition()
    updateJumpVisibility()
  }

  function handleScroll() {
    const position = container.scrollTop
    const atBottom = isLogAtBottom(container)
    if (atBottom && (detailResize?.snapshot ?? readingPosition)?.atBottom === false) {
      scrollInputUntil = -Infinity
    }
    if (shouldHoldTail() && !atBottom) {
      restorePosition()
    } else if (detailResize) {
      const max = logScrollEnd(container)
      if (Math.abs(position - Math.min(detailResize.scrollTop, max)) > 0.5) {
        readingPosition = detailResize.snapshot = capturePosition()
        detailResize.scrollTop = position
      }
    } else if (readingPosition?.scrollTop !== position) {
      readingPosition = capturePosition(true)
    }
    updateJumpVisibility()
    if (stickyFrame !== null) return
    const schedule = globalThis.requestAnimationFrame ?? ((callback) => setTimeout(callback, 16))
    stickyFrame = schedule(() => {
      stickyFrame = null
      updateStickyGroup()
    })
  }

  function detachContainer() {
    stopScrollbarDrag?.()
    scrollInputUntil = -Infinity
    container?.removeEventListener?.('scroll', handleScroll)
    observer?.disconnect()
    observer = null
    container?.ownerDocument?.fonts?.removeEventListener?.('loadingdone', invalidateLayout)
    container?.ownerDocument?.fonts?.removeEventListener?.('loadingerror', invalidateLayout)
    mutations?.disconnect()
    mutations = null
    invalidateLayout()
    container = null
  }

  function bindContainer() {
    const next = root.value?.querySelector?.('.n-scrollbar-container') ?? null
    if (next === container) return
    detachContainer()
    container = next
    container?.addEventListener?.('scroll', handleScroll, { passive: true })
    readingPosition = capturePosition()
    updateJumpVisibility()
    if (container && globalThis.ResizeObserver) {
      observer = new ResizeObserver(() => {
        restorePosition()
        updateStickyGroup()
      })
      observer.observe(container)
      const lines = root.value?.querySelector?.('.log-output__lines')
      if (lines) observer.observe(lines)
      if (lines && globalThis.MutationObserver) {
        mutations = new MutationObserver(invalidateLayout)
        mutations.observe(lines, {
          childList: true,
          characterData: true,
          attributes: true,
          subtree: true
        })
        const document = container.ownerDocument
        if (document?.documentElement) {
          mutations.observe(document.documentElement, {
            attributes: true,
            attributeFilter: ['class', 'style', 'data-mower-theme', 'data-window-shell-theme']
          })
        }
        document?.fonts?.addEventListener?.('loadingdone', invalidateLayout)
        document?.fonts?.addEventListener?.('loadingerror', invalidateLayout)
      }
    }
  }

  function jumpToLatest() {
    beforeUpdate = null
    scrollInputUntil = -Infinity
    scrollLogToBottom(container)
    readingPosition = capturePosition()
    if (detailResize) {
      detailResize.snapshot = readingPosition
      detailResize.scrollTop = readingPosition?.scrollTop ?? 0
    }
    updateJumpVisibility()
    updateStickyGroup()
  }

  function preserveInventoryPosition() {
    const snapshot = captureBeforeLayout()
    nextTick(() => {
      if (disposed) return
      restoreLogScroll(container, snapshot, autoScroll())
      readingPosition = capturePosition()
      updateJumpVisibility()
      updateStickyGroup()
    })
  }

  function startDetailResize() {
    if (detailResize) return
    const snapshot = captureBeforeLayout()
    if (snapshot) detailResize = { snapshot, scrollTop: snapshot.scrollTop }
  }

  function updateDetailResize() {
    if (!observer) restorePosition()
  }

  function takeDetailPosition() {
    const snapshot = detailResize?.snapshot
    detailResize = null
    return snapshot
  }

  function finishDetailResize() {
    const snapshot = takeDetailPosition()
    if (snapshot) restorePosition(snapshot)
  }

  function interruptDetailResize() {
    const snapshot = takeDetailPosition()
    if (snapshot) beforeUpdate = snapshot
  }

  onMounted(() => {
    nextTick(() => {
      if (disposed) return
      bindContainer()
      const lines = renderInputs?.()?.[0] ?? []
      lastLineCount = lines.length
      lastLineKey =
        lastLineCount > 0
          ? (lines[lastLineCount - 1]?.id ?? lines[lastLineCount - 1]?.text ?? lastLineCount)
          : null
      if (autoScroll()) jumpToLatest()
      else updateStickyGroup()
    })
  })
  watch(
    renderInputs,
    (current) => {
      const lines = current?.[0] ?? []
      const count = lines.length
      const latestKey = count > 0 ? (lines[count - 1]?.id ?? lines[count - 1]?.text ?? count) : null
      const hasNewLines = count > lastLineCount || (count > 0 && latestKey !== lastLineKey)
      lastLineCount = count
      lastLineKey = latestKey
      if (!detailResize) beforeUpdate = captureBeforeLayout(hasNewLines)
    },
    { deep: true, flush: 'pre' }
  )
  watch(autoScroll, (enabled, previous) => {
    if (!enabled || previous) return
    nextTick(() => {
      if (disposed) return
      bindContainer()
      jumpToLatest()
    })
  })
  onUpdated(() => {
    bindContainer()
    if (beforeUpdate) {
      restorePosition(beforeUpdate)
      beforeUpdate = null
    }
    updateStickyGroup()
  })
  onBeforeUnmount(() => {
    disposed = true
    detachContainer()
    if (stickyFrame !== null) {
      const cancel = globalThis.cancelAnimationFrame ?? clearTimeout
      cancel(stickyFrame)
    }
  })

  return {
    stickyGroup,
    showJumpToLatest,
    jumpToLatest,
    noteScrollInput,
    startScrollbarDrag,
    preserveInventoryPosition,
    startDetailResize,
    updateDetailResize,
    finishDetailResize,
    interruptDetailResize
  }
}
