// 悬停提示：鼠标停在带 title 的元素上，或用键盘把焦点移到它上面时，显示应用自己的提示，
// 代替出现慢、外观随系统变化的原生提示。第一次停留约 0.3 秒后出现；刚有提示显示过时，
// 移到相邻元素立即出现。按下鼠标、按键或滚动时收起，移开后恢复元素的 title。

export const SHOW_DELAY = 300
export const WARM_WINDOW = 600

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

// title 与元素上完整显示的文字相同时提示是多余的；文字被截断（例如省略号）时仍然显示。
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

// 提示显示期间取下元素的 title，避免原生提示同时出现；只靠 title 得到名称或说明的元素，
// 暂时用 aria-label 或 aria-description 保留，屏幕阅读器读到的内容不变。
function take(element) {
  const title = element.getAttribute('title')
  if (title === null) return element.dataset.mowerTitle ?? ''
  element.dataset.mowerTitle = title
  element.removeAttribute('title')
  const named =
    element.hasAttribute('aria-label') ||
    element.hasAttribute('aria-labelledby') ||
    Boolean(element.textContent.trim())
  const described =
    element.hasAttribute('aria-describedby') || element.hasAttribute('aria-description')
  if (!named) {
    element.setAttribute('aria-label', title)
    element.dataset.mowerTitleAria = 'aria-label'
  } else if (!described) {
    element.setAttribute('aria-description', title)
    element.dataset.mowerTitleAria = 'aria-description'
  }
  return title
}

function giveBack(element) {
  const title = element.dataset.mowerTitle
  if (title === undefined) return
  delete element.dataset.mowerTitle
  // 提示期间 title 若被页面更新过，保留新值。
  if (!element.hasAttribute('title')) element.setAttribute('title', title)
  const added = element.dataset.mowerTitleAria
  if (added) {
    delete element.dataset.mowerTitleAria
    element.removeAttribute(added)
  }
}

// 监听整个文档，找到指针或焦点所在、带 title 的元素。show(element, text, keys) 显示提示，hide() 收起。
export function createHoverTips({
  root = globalThis.document,
  show,
  hide,
  delay = SHOW_DELAY,
  warm = WARM_WINDOW,
  now = () => globalThis.performance?.now() ?? Date.now()
}) {
  let anchor = null
  let byKeyboard = false
  let timer = 0
  let visible = false
  let hiddenAt = -Infinity
  const holderOf = (target) => target?.closest?.('[title], [data-mower-title]') ?? null

  // 页面在提示期间重新写入 title（例如“已复制”）时，取下新值并更新提示。
  const observer =
    typeof MutationObserver === 'undefined'
      ? null
      : new MutationObserver(() => {
          if (!anchor?.hasAttribute('title')) return
          giveBack(anchor)
          const text = take(anchor).trim()
          if (visible) {
            if (text) show(anchor, text, formatShortcuts(anchor.getAttribute('aria-keyshortcuts')))
            else conceal()
          }
        })

  function reveal() {
    timer = 0
    if (!anchor?.isConnected) return release()
    const text = (anchor.dataset.mowerTitle ?? '').trim()
    if (!text) return
    visible = true
    show(anchor, text, formatShortcuts(anchor.getAttribute('aria-keyshortcuts')))
  }

  // 收起提示，但在指针离开之前不还原 title，避免点击后原生提示又冒出来。
  function conceal({ cool = false } = {}) {
    clearTimeout(timer)
    timer = 0
    if (!visible) return
    visible = false
    hiddenAt = cool ? -Infinity : now()
    hide()
  }

  function release() {
    conceal()
    observer?.disconnect()
    if (anchor) giveBack(anchor)
    anchor = null
    byKeyboard = false
  }

  function engage(element, keyboard) {
    if (element === anchor) return
    release()
    anchor = element
    byKeyboard = keyboard
    const text = take(element).trim()
    observer?.observe(element, { attributes: true, attributeFilter: ['title'] })
    if (!text || (!keyboard && repeatsVisibleText(element, text))) return
    const wait = now() - hiddenAt < warm ? 0 : delay
    timer = setTimeout(reveal, wait)
  }

  const listeners = {
    pointerover(event) {
      if (event.pointerType === 'touch') return
      const holder = holderOf(event.target)
      if (holder) engage(holder, false)
      else if (anchor && !byKeyboard) release()
    },
    pointerout(event) {
      if (!anchor || byKeyboard) return
      if (event.relatedTarget && anchor.contains(event.relatedTarget)) return
      release()
    },
    focusin(event) {
      const holder = holderOf(event.target)
      if (holder && event.target.matches?.(':focus-visible')) engage(holder, true)
    },
    focusout(event) {
      if (!anchor || !byKeyboard) return
      if (event.relatedTarget && anchor.contains(event.relatedTarget)) return
      release()
    },
    pointerdown: () => conceal({ cool: true }),
    keydown(event) {
      if (event.key === 'Escape' || !byKeyboard) conceal({ cool: true })
    },
    wheel: () => conceal({ cool: true }),
    scroll: () => conceal({ cool: true })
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
