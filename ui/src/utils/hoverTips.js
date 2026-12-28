// 鼠标悬停或键盘聚焦时显示 data-tip。连续浏览相邻提示时跳过首次等待。

export const SHOW_DELAY = 300
export const WARM_WINDOW = 600

export const tipProps = (text) => ({ 'data-tip': text, 'aria-description': text })

const clamp = (value, min, max) => Math.min(Math.max(value, min), Math.max(min, max))

// 提示框的位置：默认在元素下方居中，下方放不下时改到上方；左右方向同理。
// anchor 与 viewport 使用同一坐标系；返回提示框左上角的位置和实际所在的一侧。
export function placeTip(anchor, size, viewport, { side = 'bottom', gap = 6, margin = 8 } = {}) {
  const room = {
    bottom: viewport.height - anchor.bottom - gap - margin,
    top: anchor.top - gap - margin,
    right: viewport.width - anchor.right - gap - margin,
    left: anchor.left - gap - margin
  }
  const opposite = { bottom: 'top', top: 'bottom', right: 'left', left: 'right' }
  const need = side === 'bottom' || side === 'top' ? size.height : size.width
  let placement = side
  if (room[side] < need && room[opposite[side]] >= need) placement = opposite[side]
  let x
  let y
  if (placement === 'bottom' || placement === 'top') {
    x = anchor.left + anchor.width / 2 - size.width / 2
    y = placement === 'bottom' ? anchor.bottom + gap : anchor.top - gap - size.height
  } else {
    x = placement === 'right' ? anchor.right + gap : anchor.left - gap - size.width
    y = anchor.top + anchor.height / 2 - size.height / 2
  }
  return {
    x: clamp(x, margin, viewport.width - margin - size.width),
    y: clamp(y, margin, viewport.height - margin - size.height),
    placement
  }
}

// aria-keyshortcuts 中的快捷键写成提示里的按键文字，例如 Control+Shift+S 写成 Ctrl+Shift+S。
export function formatShortcuts(value) {
  if (!value) return []
  return value
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((shortcut) =>
      shortcut
        .split('+')
        .map((key) => (key === 'Control' ? 'Ctrl' : key))
        .join('+')
    )
}

const normalize = (text) => text.replace(/\s+/g, ' ').trim()

// 文字被截断（例如省略号）时仍然显示提示。
export function repeatsVisibleText(element, text) {
  if (normalize(element.innerText ?? '') !== normalize(text)) return false
  const nodes = [element, ...Array.from(element.querySelectorAll('*')).slice(0, 40)]
  return !nodes.some(
    (node) =>
      node.clientWidth > 0 &&
      node.scrollWidth > node.clientWidth + 1 &&
      getComputedStyle(node).overflowX !== 'visible'
  )
}

// 只清理提示补充的无障碍属性，保留控件自行更新的名称和说明。
function describe(element, text) {
  const label = element.getAttribute('aria-label')
  if (label === text) return
  const named = label || element.hasAttribute('aria-labelledby') || element.textContent.trim()
  if (
    named &&
    (element.hasAttribute('aria-describedby') || element.hasAttribute('aria-description'))
  )
    return
  const name = named ? 'aria-description' : 'aria-label'
  element.setAttribute(name, text)
  return () => {
    if (element.getAttribute(name) === text) element.removeAttribute(name)
  }
}

export function createHoverTips({
  root = globalThis.document,
  show,
  hide,
  delay = SHOW_DELAY,
  warm = WARM_WINDOW,
  now = () => globalThis.performance?.now() ?? Date.now()
}) {
  let pointer = null
  let target = null
  let byKeyboard = false
  let muted = null
  let anchor = null
  let text = ''
  let clearDescription
  let dismissed = false
  let timer = 0
  let visible = false
  let hiddenAt = -Infinity

  // Naive UI 等组件也会写入 title。空 title 阻断浏览器向上查找祖先的提示，
  // 即使焦点移到别处或提示已收起，也要等鼠标离开后才能还原。
  function muteNativeTitle(records) {
    const element = pointer?.closest?.('[title]')
    if (muted) {
      const updated = records.some(
        (record) => record.target === muted.element && record.attributeName === 'title'
      )
      if (!updated && muted.element.getAttribute('title') === '') {
        if (element === muted.element) return
        muted.element.setAttribute('title', muted.value)
      }
      muted.clearDescription?.()
      muted = null
    }
    const value = element?.getAttribute('title')
    if (value) {
      muted = { element, value, clearDescription: describe(element, value) }
      element.setAttribute('title', '')
    }
  }

  function reveal() {
    timer = 0
    if (!anchor?.isConnected) return release()
    if (!byKeyboard && repeatsVisibleText(anchor, text)) return conceal()
    visible = true
    show(anchor, text, formatShortcuts(anchor.getAttribute('aria-keyshortcuts')))
  }

  function conceal({ cool = false } = {}) {
    clearTimeout(timer)
    timer = 0
    if (!visible) return
    visible = false
    hiddenAt = cool ? -Infinity : now()
    hide()
  }

  function dismiss() {
    dismissed = true
    conceal({ cool: true })
  }

  function engage(element, keyboard) {
    const value =
      element?.getAttribute('data-tip') ??
      (element === muted?.element ? muted.value : element?.getAttribute('title'))
    const next = (value ?? '').trim()
    const changed = anchor !== element || byKeyboard !== keyboard
    if (!changed && next === text) return
    if (changed) {
      conceal()
      dismissed = false
    }
    clearDescription?.()
    anchor = element
    byKeyboard = keyboard
    text = next
    clearDescription = text && anchor.hasAttribute('data-tip') ? describe(anchor, text) : undefined
    if (!text || dismissed) return conceal()
    if (visible) return reveal()
    if (!timer) timer = setTimeout(reveal, now() - hiddenAt < warm ? 0 : delay)
  }

  // 只观察提示属性。控件可在指针不动时首次设置、修改或清除提示。
  const observer =
    typeof MutationObserver === 'undefined'
      ? null
      : new MutationObserver((records) => {
          if (records.some((r) => r.target.contains(pointer) || r.target.contains(target)))
            sync(byKeyboard, records)
        })

  function sync(keyboard = byKeyboard, records = observer?.takeRecords() ?? []) {
    observer?.disconnect()
    muteNativeTitle(records)
    engage(target?.closest?.('[data-tip], [title]') ?? null, keyboard)
    if (target || pointer) {
      observer?.observe(root, {
        subtree: true,
        attributes: true,
        attributeFilter: ['title', 'data-tip']
      })
    }
  }

  function release() {
    pointer = target = null
    sync(false)
  }

  const listeners = {
    pointerover(event) {
      if (event.pointerType === 'touch') return
      pointer = target = event.target
      sync(false)
    },
    pointerout(event) {
      if (event.pointerType === 'touch' || !pointer) return
      if (!byKeyboard && event.relatedTarget && anchor?.contains(event.relatedTarget)) return
      if (!byKeyboard) target = null
      pointer = null
      sync()
    },
    focusin(event) {
      if (!event.target.matches?.(':focus-visible')) return
      target = event.target
      sync(true)
    },
    focusout(event) {
      if (!byKeyboard || (event.relatedTarget && anchor?.contains(event.relatedTarget))) return
      target = null
      sync(false)
    },
    pointerdown: dismiss,
    keydown(event) {
      if (event.key === 'Escape' || !byKeyboard) dismiss()
    },
    wheel: dismiss,
    scroll: dismiss
  }
  const options = { capture: true, passive: true }
  for (const [name, listener] of Object.entries(listeners)) {
    root.addEventListener(name, listener, options)
  }
  const view = root.defaultView
  view?.addEventListener('blur', release)

  return {
    release,
    destroy() {
      release()
      for (const [name, listener] of Object.entries(listeners)) {
        root.removeEventListener(name, listener, options)
      }
      view?.removeEventListener('blur', release)
    }
  }
}
