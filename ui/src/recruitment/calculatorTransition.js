import { motionEnabled, speed } from './useCalculatorMotion'

const ms = speed * 1.22
const options = { id: 'navigate', duration: ms, easing: 'cubic-bezier(.23,.79,.22,1)' }

function selectedTags(main, home, slot) {
  if (!slot) return []
  const focus = home && main.querySelector('.slot-focus[data-slot="' + slot + '"] .choices')
  if (focus) return [...focus.querySelectorAll('button')]
  const board = '.live-slot[data-slot="' + slot + '"] .slot-tags span'
  const inputs = main.querySelector('.tray') ? '.tray button' : '.chip[aria-pressed=true]'
  return [...main.querySelectorAll(home ? board : inputs)]
}

// 仅保留离场的首屏，历史统计和悬浮层仍由 Vue 管理。
function outgoing(main, home) {
  const copy = main.cloneNode(false)
  const header = main.querySelector('.report-heading')
  if (header) copy.append(header.cloneNode(true))
  if (home) {
    const report = main.querySelector('.report').cloneNode(false)
    const board = main.querySelector('.report__now')
    if (board) report.append(board.cloneNode(true))
    copy.append(report)
  } else {
    const calculator = main.querySelector('.rc-calculator')
    if (calculator) copy.append(calculator.cloneNode(true))
  }
  copy.querySelectorAll('[id]').forEach((el) => el.removeAttribute('id'))
  return copy
}

function fly(layer, rect, { from, node, to, destInk, destBg, fontSize }, index, play) {
  const { label, r, bg, ink } = from
  const tag = document.createElement('span')
  tag.className = 'rc-moving-tag'
  tag.textContent = label
  Object.assign(tag.style, {
    left: to.left - rect.left + 'px',
    top: to.top - rect.top + 'px',
    fontSize,
    width: to.width + 'px',
    height: to.height + 'px'
  })
  layer.append(tag)
  const dx = r.left - to.left,
    dy = r.top - to.top
  const start = `translate(${dx}px,${dy}px) scale(${r.width / to.width},${r.height / to.height})`
  const duration = ms * (0.88 + 0.035 * index)
  play(
    tag,
    [
      { transform: start, opacity: 0.95, color: ink, background: bg },
      {
        transform: `translate(${dx * 0.28}px,${dy * 0.28 - 9}px) scale(.98)`,
        opacity: 0.97,
        color: destInk,
        background: destBg,
        offset: 0.68
      },
      { transform: 'none', opacity: 0, color: destInk, background: destBg }
    ],
    { duration, easing: 'cubic-bezier(.32,.03,.15,1)' }
  ).onfinish = () => tag.remove()
  play(node, [{ opacity: 0 }, { opacity: 0, offset: 0.5 }, { opacity: 1 }], {
    duration,
    easing: 'ease-in-out'
  })
}

export function pageTransition(main, backward) {
  if (!motionEnabled(main)) return
  let animation
  return {
    start() {
      animation = main.animate(
        [
          { opacity: 0.15, transform: 'translateY(' + (backward ? -9 : 12) + 'px)' },
          { opacity: 1, transform: 'none' }
        ],
        { ...options, duration: 330 }
      )
      return Promise.allSettled([animation.finished])
    },
    cancel() {
      animation?.cancel()
    }
  }
}

export function calculatorTransition(main, home, slot, method) {
  if (!motionEnabled(main)) return
  const source = method
    ? [...method.querySelectorAll('.combo span')]
    : selectedTags(main, !home, slot)
  const motion = source
    .map((n) => {
      const style = getComputedStyle(n)
      return {
        label: n.textContent.trim(),
        r: n.getBoundingClientRect(),
        bg: style.backgroundColor,
        ink: style.color
      }
    })
    .filter((m) => m.r.width)
  const positions = [...main.querySelectorAll('.people,.blocks')].map((n) => n.scrollTop)
  const origin = main.getBoundingClientRect()
  const layer = document.createElement('div')
  layer.className = 'rc-calculator-motion'
  layer.inert = true
  layer.setAttribute('aria-hidden', 'true')
  const old = outgoing(main, !home)
  const animations = []
  function play(node, frames, opts) {
    const anim = node.animate(frames, opts)
    animations.push(anim)
    return anim
  }
  function cancel() {
    animations.forEach((a) => a.cancel())
    layer.remove()
  }
  function start() {
    const end = selectedTags(main, home, slot)
    // 先测完所有落点，避免逐个插入飞行标签时反复布局。
    const flights = []
    for (const from of motion) {
      const node = end.find((n) => n.textContent.trim() === from.label)
      if (!node) continue
      const to = node.getBoundingClientRect()
      if (!to.width || !to.height) continue
      const { color: destInk, backgroundColor: destBg, fontSize } = getComputedStyle(node)
      flights.push({ from, node, to, destInk, destBg, fontSize })
    }
    const incoming =
      !method &&
      slot &&
      main.querySelector((home ? '.live-slot' : '.slots button') + '[data-slot="' + slot + '"]')
    main.parentElement.append(layer)
    const rect = layer.getBoundingClientRect()
    Object.assign(old.style, {
      position: 'absolute',
      left: origin.left - rect.left + 'px',
      top: origin.top - rect.top + 'px',
      width: origin.width + 'px'
    })
    layer.append(old)
    old.querySelectorAll('.people,.blocks').forEach((n, i) => (n.scrollTop = positions[i]))
    const dir = home ? -1 : 1
    flights.forEach((flight, i) => fly(layer, rect, flight, i, play))
    play(
      old,
      [
        { opacity: 1, transform: 'none' },
        { opacity: 0, transform: `translateX(${-dir * 22}px) scale(.987)` }
      ],
      { ...options, duration: ms * 0.56, fill: 'forwards' }
    ).onfinish = () => old.remove()
    play(
      main,
      [
        { opacity: 0, transform: `translateX(${dir * 24}px) scale(.988)` },
        { opacity: 1, transform: 'none' }
      ],
      { ...options, delay: ms * 0.08, fill: 'backwards' }
    ).onfinish = () => layer.remove()
    if (incoming)
      play(
        incoming,
        [
          { boxShadow: 'inset 0 0 0 2px transparent' },
          { boxShadow: 'inset 0 0 0 2px var(--rim,#96d1ba)', offset: 0.38 },
          { boxShadow: getComputedStyle(incoming).boxShadow }
        ],
        { duration: ms * 1.55, easing: 'ease-out' }
      )
    return Promise.allSettled(animations.map((a) => a.finished))
  }
  return { start, cancel }
}
