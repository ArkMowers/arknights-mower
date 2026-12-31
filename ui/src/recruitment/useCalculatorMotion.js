import { nextTick } from 'vue'

export const speed = 410
export const motionEnabled = (node) =>
  node?.isConnected &&
  node.animate &&
  !window.matchMedia?.('(prefers-reduced-motion:reduce)').matches
const timing = 'cubic-bezier(.19,.79,.24,1)'
const targets =
  '.cellOp,.person,.inlineTags,.rating,.matchHead h2,.matchHead .sub,.menu,.tray button,.empty,.panelBody,.tagGroup'
function visibleNodes(main) {
  const scope = main.querySelector('.blocks')?.getBoundingClientRect()
  const people = main.querySelector('.people')?.getBoundingClientRect()
  return Array.from(main.querySelectorAll(targets)).filter((n) => {
    const area = n.closest('.blocks') ? scope : n.closest('.people') ? people : null
    if (!area) return true
    const r = n.getBoundingClientRect()
    return r.bottom >= area.top && r.top <= area.bottom
  })
}

// 在 Vue 更新前后对比可见头像的位置，保留仍在列表中的头像。
export function useCalculatorMotion(root, overlay) {
  let revision = 0
  return async (reason, direction = 1) => {
    const main = root.value,
      fade = overlay.value
    if (!main || !fade) return
    const ticket = ++revision
    const animate = motionEnabled(main)
    const before = new Map()
    fade.replaceChildren()
    if (animate) {
      visibleNodes(main).forEach((node) => {
        const box = node.getBoundingClientRect()
        before.set(node, { box, label: node.textContent })
      })
    }

    // 调用方在拍下旧布局后才修改响应式状态。等同一事件中的修改入队，再量新布局。
    await Promise.resolve()
    await nextTick()
    if (ticket !== revision || !main.isConnected) return
    const blocks = main.querySelector('.blocks'),
      people = main.querySelector('.people')
    if (blocks && !['cat', 'filter', 'sort', 'order'].includes(reason)) blocks.scrollTop = 0
    if (people && ['owned', 'search'].includes(reason)) people.scrollTop = 0
    if (people && ['tab', 'pick'].includes(reason)) {
      const active = people.querySelector('[aria-pressed="true"]')
      if (active) {
        const delta = active.getBoundingClientRect().top - people.getBoundingClientRect().top
        if (delta < 0 || delta + active.offsetHeight > people.clientHeight)
          people.scrollTop += delta - (people.clientHeight - active.offsetHeight) * 0.5
      }
    }

    if (!animate) return
    if (reason === 'slot') {
      main.querySelectorAll('.slots button[aria-pressed=true]').forEach((n) =>
        n.animate(
          [
            { transform: 'scale(.93)', opacity: 0.65 },
            { transform: 'scale(1)', opacity: 1 }
          ],
          { duration: speed, easing: timing }
        )
      )
    }
    const slide = reason === 'tab' || reason === 'scope' || reason === 'slot'
    const host = fade.getBoundingClientRect()
    const nodes = visibleNodes(main)
    const onlyMenu = reason === 'filter' || reason === 'sort'
    for (const [node, old] of before) {
      if (onlyMenu || node.isConnected || !node.matches('.person,.cellOp') || !old.box.width)
        continue
      const box = old.box
      const ghost = node.cloneNode(true)
      Object.assign(ghost.style, {
        position: 'absolute',
        pointerEvents: 'none',
        top: box.top - host.top + 'px',
        left: box.left - host.left + 'px',
        width: box.width + 'px',
        height: box.height + 'px'
      })
      fade.append(ghost)
      const anim = ghost.animate(
        [
          { opacity: 0.84, transform: 'none' },
          { opacity: 0, transform: slide ? `translateX(${-direction * 21}px)` : 'scale(.9)' }
        ],
        { duration: speed * 0.44, easing: 'ease-out', fill: 'forwards' }
      )
      anim.onfinish = () => ghost.remove()
    }
    const measures = nodes.map((n) => n.getBoundingClientRect())
    nodes.forEach((n, i) => {
      const old = before.get(n),
        box = measures[i]
      const deltaX = old ? old.box.left - box.left : 0,
        deltaY = old ? old.box.top - box.top : 0
      if (onlyMenu && !n.matches('.menu')) return
      const isPerson = n.matches('.cellOp,.person')
      const title = n.matches('.inlineTags,.rating,.matchHead h2,.matchHead .sub')
      if (old && (!title || old.label === n.textContent)) {
        if (!isPerson || Math.abs(deltaX) + Math.abs(deltaY) < 2) return
        if (Math.abs(deltaY) > 180 || Math.abs(deltaX) > 260) return
        n.getAnimations()
          .filter((a) => a.id === 'move')
          .forEach((a) => a.cancel())
        n.animate([{ transform: `translate(${deltaX}px,${deltaY}px)` }, { transform: 'none' }], {
          duration: speed,
          easing: timing,
          id: 'move'
        })
        return
      }
      if (n.matches('.tagGroup') && reason !== 'cat') return
      const stagger = isPerson ? Array.from(n.parentElement.children).indexOf(n) % 6 : 0
      const delay = isPerson ? Math.round(speed * (0.09 + 0.031 * stagger)) : 0
      const turn = n.matches('.matchHead .sub')
      const start = turn
        ? 'translateY(6px) rotateX(-55deg)'
        : slide || n.matches('.panelBody,.tagGroup')
          ? `translateX(${direction * (isPerson ? 32 : 15)}px)`
          : isPerson
            ? 'translateY(10px) scale(.94)'
            : 'translateY(6px)'
      n.animate(
        [
          { opacity: 0, transform: start },
          { opacity: 1, transform: 'none' }
        ],
        {
          duration: speed * (turn ? 0.77 : 1),
          delay,
          easing: timing,
          fill: 'backwards',
          id: 'enter'
        }
      )
    })
  }
}

export async function rotateWay(control) {
  if (!motionEnabled(control)) return
  await nextTick()
  const pack = control.closest('.pack')
  if (!pack) return
  const fraction = control.querySelector('.fraction')
  const roll = (el, start, end, duration) => {
    el.getAnimations()
      .filter((a) => a.id === 'rotateWay')
      .forEach((a) => a.cancel())
    el.animate([start, end], { id: 'rotateWay', duration: speed * duration, easing: timing })
  }
  roll(
    pack.querySelector('.method[aria-hidden=false]'),
    { transform: 'translateX(-7px)', opacity: 0.12 },
    { transform: 'none', opacity: 1 },
    0.9
  )
  roll(
    control.querySelector('svg'),
    { transform: 'rotate(0deg)' },
    { transform: 'rotate(180deg)' },
    1
  )
  roll(
    fraction,
    { transform: 'translateY(4px)', opacity: 0.15 },
    { transform: 'none', opacity: 1 },
    0.72
  )
}
