import { playBranch } from './recordPlayback'

const reduce = () => window.matchMedia('(prefers-reduced-motion: reduce)')
export function enterHistory(main, direction) {
  const reduced = reduce()
  if (reduced.matches) return
  const x = 12 * direction
  main.getAnimations().forEach((a) => a.cancel())
  const options = { easing: 'cubic-bezier(.18,.78,.24,1)', duration: 300 }
  main.animate(
    [
      { opacity: 0.14, transform: 'translate(' + x + 'px, ' + (x ? 0 : 6) + 'px)' },
      { opacity: 1, transform: 'none' }
    ],
    options
  )
  main.querySelectorAll('article[data-active] .rh-group').forEach((node, i) =>
    node.animate(
      [
        { opacity: 0.1, transform: 'translateY(8px)' },
        { opacity: 1, transform: 'none' }
      ],
      { ...options, delay: Math.min(i, 3) * 28, fill: 'backwards' }
    )
  )
}

// 每次只接管当前时间线的翻页与回放，切换筛选或离开页面时统一释放。
export function attachPages(main, pages, key, select, position) {
  const reduced = reduce()
  const controller = new AbortController()
  const { signal } = controller
  const glide = 215
  const deck = main.querySelector('.rh-deck'),
    scroller = deck.querySelector('.rh-scroll')
  const items = [...scroller.children],
    marks = [...deck.querySelectorAll('.rh-rail button')]
  const rail = deck.querySelector('.rh-rail')
  const count = Math.min(5, items.length)
  let first = Math.min(position?.first ?? 0, items.length - count)
  const edges = rail
    ? [-2, -1, count, count + 1].map((y) => {
        const edge = document.createElement('i')
        edge.className = 'rh-fog' + (y === -2 || y > count ? ' far' : '')
        edge.style.setProperty('--y', y)
        edge.setAttribute('aria-hidden', 'true')
        rail.append(edge)
        return { edge, y }
      })
    : []

  const tabs = [...main.querySelectorAll('button[data-page-index]')]
  const live = deck.querySelector('.rh-live')
  let current = -1,
    fade,
    last = 0,
    delta = 0,
    locked = false,
    playback,
    leaving,
    prevStep = 0,
    lastFlip = 0
  function hint() {
    clearTimeout(fade)
    deck.classList.add('moving')
    fade = setTimeout(() => deck.classList.remove('moving'), 650)
  }
  function sync(i, notify = true) {
    if (i === current) return
    playback?.()
    current = i
    select(pages[i].key)
    const previous = first
    // 选中项越过可见边缘时只滚动超出的距离。
    first = Math.max(i - count + 1, Math.min(first, i))
    if (rail) {
      rail.style.setProperty('--tick', i - first)
      for (const { edge, y } of edges) edge.classList.toggle('empty', !items[first + y])
    }
    items.forEach((node, j) => {
      node.toggleAttribute('data-active', i === j)
      node.inert = i !== j
      if (marks[j]) {
        marks[j].hidden = j < first || j >= first + count
        marks[j].setAttribute('aria-current', String(j === i))
        if (notify && !reduced.matches && previous !== first && !marks[j].hidden && j !== i) {
          marks[j].animate(
            [
              { transform: `translateY(${Math.sign(first - previous) * 18}px)`, opacity: 0.4 },
              { transform: 'none', opacity: 1 }
            ],
            { duration: glide, easing: 'ease-out' }
          )
        }
      }
    })
    for (const tab of tabs) {
      const selected = Number(tab.dataset.pageIndex) === i
      tab.setAttribute('aria-pressed', String(selected))
      if (selected && tab.offsetHeight && tab.closest('aside')) {
        const side = tab.parentElement,
          bounds = side.getBoundingClientRect(),
          rect = tab.getBoundingClientRect()
        const by =
          rect.bottom > bounds.bottom - 25 || rect.top < bounds.top + 25
            ? rect.top - bounds.top + (rect.height - bounds.height) / 2
            : 0
        if (by)
          side.scrollBy({ top: by, behavior: reduced.matches || !notify ? 'instant' : 'smooth' })
      }
      if (selected && tab.offsetWidth && tab.closest('.rh-strip')) {
        const strip = tab.parentElement
        strip.scrollTo({
          left:
            tab.getBoundingClientRect().left -
            strip.getBoundingClientRect().left +
            strip.scrollLeft +
            (tab.offsetWidth - strip.clientWidth) / 2,
          behavior: reduced.matches || !notify ? 'instant' : 'smooth'
        })
      }
    }
    playback = playBranch(items[current], scroller, reduced)
    if (notify) {
      hint()
      live.textContent = pages[i].label
    }
  }
  function go(i, backward = false) {
    if (!items[i] || i === current) return
    leaving?.remove()
    const prev = items[current],
      dir = Math.sign(i - current),
      pos = prev.offsetTop - scroller.scrollTop
    prev.getAnimations().forEach((a) => a.cancel())
    const transition = !reduced.matches
    if (transition) {
      leaving = prev.cloneNode(true)
      leaving.classList.add('rh-ghost')
      leaving.removeAttribute('data-active')
      leaving.inert = true
      leaving.querySelector('.rh-bot')?.remove()
      leaving.style.top = pos + 'px'
      deck.insertBefore(leaving, scroller.nextSibling)
    }
    scroller.classList.add('manual')
    sync(i)
    const end =
      items[i].offsetTop +
      (backward ? Math.max(0, items[i].offsetHeight - scroller.clientHeight) : 0)
    scroller.scrollTop = end
    scroller.classList.remove('manual')
    if (transition) {
      const distance = 32 * dir
      const old = leaving
      const out = old.animate(
        [
          { opacity: 0.75, transform: 'none' },
          { opacity: 0, transform: 'translateY(' + -distance * 0.58 + 'px)' }
        ],
        { duration: glide * 0.48, easing: 'ease-out', fill: 'both' }
      )
      out.onfinish = () => old.remove()
      scroller.animate(
        [
          { opacity: 0.08, transform: 'translateY(' + distance + 'px)' },
          { opacity: 1, transform: 'none' }
        ],
        { duration: glide, easing: 'cubic-bezier(.18,.8,.22,1)' }
      )
    }
  }
  function track() {
    if (!deck.isConnected) return
    hint()
    const center = scroller.scrollTop + scroller.clientHeight / 2
    const adjacent = items.findIndex((node) => node.offsetTop + node.offsetHeight > center)
    if (adjacent >= 0) sync(adjacent)
  }
  sync(
    Math.max(
      0,
      pages.findIndex((p) => p.key === key)
    ),
    false
  )
  const offset = position?.key === pages[current].key ? position.offset : 0
  scroller.scrollTop = items[current].offsetTop + offset
  if (position && main.querySelector('aside')) main.querySelector('aside').scrollTop = position.side
  if (rail) {
    scroller.addEventListener('scroll', track, { passive: true, signal })
    deck.addEventListener(
      'pointermove',
      (e) =>
        deck.classList.toggle(
          'near',
          e.pointerType !== 'touch' && deck.getBoundingClientRect().right - e.clientX < 56
        ),
      { signal }
    )
    deck.addEventListener('pointerleave', () => deck.classList.remove('near'), { signal })
    deck.addEventListener(
      'wheel',
      (e) => {
        if (e.ctrlKey || Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return
        const step =
          e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? scroller.clientHeight : 1)
        const gap = e.timeStamp - last,
          dir = Math.sign(step)
        const notch =
          Math.abs(step) >= 40 && gap > 36 && Math.abs(step) >= Math.abs(prevStep) * 0.95
        if (
          gap > 108 ||
          dir !== Math.sign(prevStep) ||
          notch ||
          (e.timeStamp - lastFlip > 165 && Math.abs(step) > Math.abs(prevStep) + 4)
        ) {
          delta = 0
          locked = false
        }
        last = e.timeStamp
        prevStep = step
        if (locked) {
          e.preventDefault()
          return
        }
        const item = items[current]
        const onRail = rail?.contains(e.target)
        if (onRail) e.preventDefault()
        const within = scroller.scrollTop - item.offsetTop
        const room = dir === 1 ? item.offsetHeight - scroller.clientHeight - within : within
        if (!onRail && room > (dir === 1 ? 14 : 1)) {
          if (Math.abs(step) >= room) {
            e.preventDefault()
            scroller.scrollTop += dir * room
            delta = step
            locked = true
            lastFlip = e.timeStamp
          }
          return
        }
        if (!items[current + dir]) return
        e.preventDefault()
        delta += step
        if (Math.abs(delta) < 6) return
        locked = true
        lastFlip = e.timeStamp
        go(current + dir, !onRail && dir === -1)
      },
      { passive: false, signal }
    )
  }
  return {
    go,
    position() {
      return {
        key: pages[current].key,
        first,
        offset: Math.max(0, scroller.scrollTop - items[current].offsetTop),
        side: main.querySelector('aside')?.scrollTop || 0
      }
    },
    destroy() {
      controller.abort()
      playback?.()
      clearTimeout(fade)
      leaving?.remove()
      deck.classList.remove('near', 'moving')
      edges.forEach(({ edge }) => edge.remove())
      scroller.getAnimations().forEach((animation) => animation.cancel())
    }
  }
}
