import { onBeforeUnmount, nextTick } from 'vue'

export const durationMs = 490
export const reduced = () =>
  typeof window === 'undefined' ||
  !window.matchMedia ||
  window.matchMedia('(prefers-reduced-motion: reduce)').matches ||
  !Element.prototype.animate
const curve = 'cubic-bezier(.21,.76,.22,1)'

// 只移动字面，按钮留在排版位置，避免文字摆动时反复触发相邻标签的悬停。
export function createCloudSway(field) {
  const moving = new Map()
  let frame = 0,
    last = 0,
    pointer,
    previous

  function push(dt) {
    const bounds = field.getBoundingClientRect()
    const x = pointer.x - bounds.left,
      y = pointer.y - bounds.top
    const dx = previous ? pointer.x - previous.x : 0
    const dy = previous ? pointer.y - previous.y : 0
    const speed = Math.min(1, (540 * dt) / Math.max(1, Math.hypot(dx, dy)))
    for (const button of field.children) {
      const place = button._place
      if (!place) continue
      const u = (x - place.x - place.w / 2) / (165 + place.w / 2)
      const v = (y - place.y - place.h / 2) / (123 + place.h / 2)
      const weight = 1 - u * u - v * v
      if (weight <= 0) continue
      const label = button.firstElementChild
      const state = moving.get(label) || { x: 0, y: 0, vx: 0, vy: 0 }
      const gain = weight ** 2 * (3.4 - place.score)
      state.vx += dx * speed * gain
      state.vy += (previous ? dy * speed * 0.72 : -16) * gain
      moving.set(label, state)
    }
    previous = pointer
    pointer = null
  }
  function reset(label) {
    label.style.removeProperty('translate')
    label.style.removeProperty('rotate')
    moving.delete(label)
  }
  function stop() {
    cancelAnimationFrame(frame)
    frame = last = 0
    previous = pointer = null
    for (const label of moving.keys()) reset(label)
  }
  function tick(now) {
    if (!field.isConnected || reduced()) return stop()
    const dt = last ? Math.min((now - last) / 1000, 1 / 30) : 1 / 60
    last = now
    if (pointer) push(dt)
    for (const [label, s] of moving) {
      s.vx -= (270 * s.x + 18 * s.vx) * dt
      s.vy -= (270 * s.y + 18 * s.vy) * dt
      s.x += s.vx * dt
      s.y += s.vy * dt
      if (Math.hypot(s.x, s.y, s.vx / 16, s.vy / 16) < 0.03 || !label.isConnected) {
        reset(label)
        continue
      }
      label.style.translate = `${s.x}px ${s.y}px`
      label.style.rotate = `${s.x * 0.16}deg`
    }
    if (moving.size) frame = requestAnimationFrame(tick)
    else stop()
  }
  function move(event) {
    if (event.pointerType !== 'mouse' || field.restoring || reduced()) return
    pointer = { x: event.clientX, y: event.clientY }
    if (!frame) frame = requestAnimationFrame(tick)
  }
  return { move, stop }
}

export function useTagMotion(view) {
  const running = new Set()
  function motion(el, frames, fraction = 1, lag = 0, easing = curve) {
    if (!el || reduced()) return
    const animation = el.animate(frames, {
      duration: durationMs * fraction,
      delay: durationMs * lag,
      easing,
      fill: 'backwards'
    })
    running.add(animation)
    animation.onfinish = () => running.delete(animation)
    return animation
  }
  function settle() {
    running.forEach((anim) => anim.cancel())
    running.clear()
    view.value?.querySelectorAll('.ghost,.leaving,.labelFlight').forEach((el) => el.remove())
  }
  const box = (el) => el?.getBoundingClientRect()
  function moveLabel(from, el, forward) {
    const to = box(el)
    if (!from?.rect.width || !to?.width || from.text !== el.textContent || from.occluded)
      return false
    const stack = el.closest('.sheet'),
      bounds = box(stack)
    const dest = el.closest('.cell')
    if (dest && Number(getComputedStyle(dest).opacity) < 0.25) return false
    const wrapper = document.createElement('div')
    const name = document.createElement('span')
    wrapper.className = 'labelFlight'
    wrapper.setAttribute('aria-hidden', 'true')
    name.className = 'movingName'
    name.textContent = from.text
    wrapper.append(name)
    stack.append(wrapper)
    const measure = box(name)
    const point = (rect) => ({
      x: rect.left - bounds.left + (rect.width - measure.width) / 2,
      y: rect.top - bounds.top + (rect.height - measure.height) / 2,
      k: rect.width / measure.width
    })
    const a = point(from.rect),
      b = point(to)
    const distance = Math.hypot(b.x - a.x, b.y - a.y)
    const bend = Math.min(distance * 0.076, 30, Math.max(0, (a.y + b.y) * 0.28))
    const mid = {
      x: a.x + (b.x - a.x) * 0.45,
      y: a.y + (b.y - a.y) * 0.45 - bend,
      k: a.k + (b.k - a.k) * 0.45
    }
    const transform = (p) => 'translate3d(' + p.x + 'px,' + p.y + 'px,0) scale(' + p.k + ')'
    const style = getComputedStyle(el)
    const duration = (forward ? 0.76 : 0.71) + Math.min(0.23, distance / 1800)
    if (from.el) from.el.style.visibility = 'hidden'
    motion(el, [{ opacity: 0 }, { opacity: 0 }], duration)
    const fly = motion(
      name,
      [
        { transform: transform(a), color: from.color, fontWeight: from.weight },
        { transform: transform(mid), offset: 0.45 },
        { transform: transform(b), color: style.color, fontWeight: style.fontWeight }
      ],
      duration,
      0,
      'cubic-bezier(.22,.055,.15,1)'
    )
    fly.finished.then(
      () => wrapper.remove(),
      () => wrapper.remove()
    )
    return true
  }
  function arrive(el, dir = 0, lag = 0) {
    const entering = !!el.closest('.stack')?.querySelector('.ghost')
    motion(
      el,
      [
        {
          opacity: entering ? 0.76 : 0.18,
          transform: dir ? 'translateX(' + dir * 14 + 'px)' : 'translateY(7px)'
        },
        { opacity: 1, transform: 'none' }
      ],
      0.78,
      lag
    )
  }
  function enter(screen, old, reason, from, visited) {
    if (reduced() || !old) return
    const forward = reason === 'drill' || reason === 'direct'
    const shared = from && from.text === visited
    const target = forward
      ? view.value.querySelector('.currentTag')
      : screen.querySelector('.visited .itemName')
    const cloud = forward ? old.querySelector('.cloudField') : screen.querySelector('.cloudField')
    const flying = shared && target && moveLabel(from, target, forward)
    old.inert = true
    old.setAttribute('aria-hidden', 'true')
    old.classList.add('ghost')
    old.querySelectorAll('button').forEach((b) => b.removeAttribute('data-act'))
    old.querySelectorAll('.g-tip').forEach((t) => (t.hidden = true))
    screen.parentElement.append(old)
    const fade = motion(old, [{ opacity: 1 }, { opacity: 0 }], 0.51, 0, 'cubic-bezier(.37,0,.4,1)')
    if (cloud) {
      const layer = forward ? old.querySelector('.switchArea') : old.querySelector('.dual')
      if (layer)
        motion(layer, [{ filter: 'blur(0px)' }, { filter: 'blur(2.25px)' }], 0.48, 0, 'ease-in')
    }
    fade.finished.then(
      () => old.remove(),
      () => old.remove()
    )
    if (cloud) {
      const anchor = forward ? from?.rect : box(target)
      const center = box(cloud)
      const ox = anchor ? anchor.left + anchor.width / 2 : center.left + center.width / 2
      const oy = anchor ? anchor.top + anchor.height / 2 : center.top + center.height / 2
      const positions = Array.from(cloud.children, (word) => ({
        word,
        r: box(word),
        opacity: getComputedStyle(word).opacity
      }))
      for (const { word, r, opacity } of positions) {
        if (flying && word.classList.contains('visited')) continue
        if (r.width < 10 || r.height < 10 || Number(opacity) === 0) continue
        const dx = r.left + r.width / 2 - ox,
          dy = r.top + r.height / 2 - oy
        const distance = Math.hypot(dx, dy)
        const drift = Math.min(1, 120 / Math.max(1, distance))
        const resting = { translate: '0px 0px', opacity }
        const leaving = {
          translate: dx * drift * 0.155 + 'px ' + dy * drift * 0.155 + 'px',
          opacity: 0
        }
        if (forward)
          motion(
            word,
            [resting, leaving],
            0.49,
            Math.min(0.06, distance / 5200),
            'cubic-bezier(.15,.3,.35,1)'
          )
        else motion(word, [leaving, resting], 0.72, 0.15 + Math.min(0.17, distance / 3400))
      }
    }
    if (forward) {
      if (!flying)
        motion(
          target,
          [
            { opacity: 0, translate: '0 7px' },
            { opacity: 1, translate: '0 0' }
          ],
          0.64,
          0.19
        )
      view.value.querySelectorAll('.switcher').forEach((el) => {
        motion(
          el,
          [
            { opacity: 0, translate: '-6px 0' },
            { opacity: 1, translate: '0 0' }
          ],
          0.66,
          0.26
        )
      })
      motion(
        view.value.querySelector('.rankPosition'),
        [
          { opacity: 0, translate: '5px 0' },
          { opacity: 1, translate: '0 0' }
        ],
        0.41,
        flying ? 0.77 : 0.29
      )
      screen.querySelectorAll('.chartbox,.side,.logs').forEach((el, i) => {
        motion(
          el,
          [
            { opacity: 0, translate: '0 13px' },
            { opacity: 1, translate: '0 0' }
          ],
          0.81,
          0.18 + i * 0.069
        )
      })
      const graph = screen.querySelector('.graphic .graphLine')
      if (graph)
        motion(
          graph,
          [
            { clipPath: 'inset(0 100% 0 0)', opacity: 0.18 },
            { clipPath: 'inset(0 0% 0 0)', opacity: 1 }
          ],
          0.89,
          0.3
        )
    } else if (cloud) {
      screen
        .querySelectorAll('.cloudHead,.cloudInspect,.chartControls,.multi')
        .forEach((part, i) => {
          motion(
            part,
            [
              { opacity: 0, translate: '0 8px' },
              { opacity: 1, translate: '0 0' }
            ],
            0.72,
            0.13 + i * 0.055
          )
        })
    } else if (flying) {
      screen
        .querySelectorAll('.catalogue>.row,.indexgrid:not(.visited),.visited>:not(.itemName)')
        .forEach((el) => arrive(el, 0, 0.18))
    } else arrive(screen, -1, 0.1)
  }

  // Vue 会卸载原视图。只在切换期间保留它的静态副本，避免重复注册交互和观察器。
  async function transition(reason, visited, change) {
    settle()
    const original = view.value?.querySelector('.screen')
    const old = original && !reduced() ? original.cloneNode(true) : null
    const forward = reason !== 'list'
    const findLabel = (el) =>
      forward
        ? Array.from(el.querySelectorAll('[data-tag]'))
            .find((b) => b.dataset.tag === visited)
            ?.querySelector('.itemName')
        : el.querySelector('.currentTag')
    const label = old && (forward ? findLabel(original) : view.value.querySelector('.currentTag'))
    const cell = label?.closest('.cell')
    const style = label && getComputedStyle(label)
    const from = label
      ? {
          el: forward ? findLabel(old) : null,
          rect: box(label),
          text: label.textContent,
          color: style.color,
          weight: style.fontWeight,
          occluded: cell && Number(getComputedStyle(cell).opacity) < 0.25
        }
      : null
    change()
    await nextTick()
    const screen = view.value?.querySelector('.screen')
    if (screen && screen !== original) enter(screen, old, reason, from, visited)
  }
  onBeforeUnmount(settle)
  return { transition, arrive, motion, settle }
}

function placeSelection(group) {
  const target = group.querySelector('button[aria-pressed=true]')
  if (!target || !group.isConnected) return
  group.style.setProperty('--selection-width', target.offsetWidth + 'px')
  group.style.setProperty('--selection-left', target.offsetLeft + 'px')
}

export const vSelection = {
  mounted(group) {
    placeSelection(group)
    group.observer = new ResizeObserver(() => placeSelection(group))
    group.observer.observe(group)
  },
  updated: placeSelection,
  beforeUnmount(group) {
    group.observer.disconnect()
  }
}
