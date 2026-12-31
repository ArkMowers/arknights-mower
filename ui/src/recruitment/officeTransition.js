// 概览和详情共用同一行的标题、头像和数值。归位前遮住原行，避免半透明文字叠印。
export const translateOffice = (axis, amount) =>
  axis === 'x' ? 'translate3d(' + amount + 'px,0,0)' : 'translate3d(0,' + amount + 'px,0)'
export const reducedMotion = () =>
  window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false

export function officeTransition() {
  const parts = new Set()
  function cancel() {
    for (const part of parts) part.cancel()
    parts.clear()
  }
  function exchange(root, i, page, opening, exit, complete) {
    if (!root?.animate || reducedMotion()) {
      cancel()
      complete?.()
      return
    }
    const clip = root.querySelector('.oc-clip'),
      layer = root.querySelector('.oi-inside')
    const back = root.querySelector('.oi-inside-head'),
      deck = root.querySelector('.oi-pages')
    const handle = root.querySelector('.oc-handle'),
      header = root.querySelectorAll('.oc-meta')[page]
    const list = root.querySelector('.oi-list'),
      row = list.children[i],
      stack = header.querySelector('.oi-stack')
    const whole = 'inset(0 0 0 0)'
    // 在上一次动画中途返回时，从正在显示的位置开始。
    const bounds = getComputedStyle(clip).clipPath
    const snapshot = (node, ...fields) => {
      const style = getComputedStyle(node)
      return Object.fromEntries(fields.map((field) => [field, style[field]]))
    }
    const from = {
      mask: bounds === 'none' ? whole : bounds,
      header: snapshot(back, 'transform', 'height', 'backgroundColor'),
      stack: snapshot(stack, 'opacity', 'transform'),
      handle: snapshot(handle, 'opacity'),
      body: snapshot(deck, 'opacity', 'transform')
    }
    cancel()
    list.classList.toggle('oc-settling', !opening)
    const ms = opening ? 510 : 408
    const ease = opening ? 'cubic-bezier(.2,.78,.16,1)' : 'cubic-bezier(.45,.02,.2,1)'
    const rect = row.getBoundingClientRect(),
      viewport = clip.getBoundingClientRect()
    const dy = rect.top - viewport.top - 1
    const travel = dy + (rect.height - viewport.height) * 0.5
    const sliding = exit && Math.abs(exit.offset) > 2
    const run = (node, keys, duration = ms, delay = 0) => {
      const a = node.animate(keys, { duration, delay, easing: ease, fill: 'both' })
      parts.add(a)
      return a
    }
    const dock = {
      height: rect.height + 'px',
      transform: translateOffice('y', dy),
      backgroundColor: 'var(--surface)'
    }
    const expanded = {
      height: '46px',
      transform: translateOffice('y', 0),
      backgroundColor: 'var(--hover)'
    }
    const folded =
      'inset(' +
      Math.max(0, dy) +
      'px 0 ' +
      Math.max(0, viewport.bottom - rect.bottom - 1) +
      'px 0)'
    const mask = run(
      clip,
      opening
        ? [{ clipPath: folded }, { clipPath: whole }]
        : [{ clipPath: from.mask }, { clipPath: folded }]
    )
    const packed = { opacity: 0, transform: 'translateY(' + travel * 0.22 + 'px) scale(.93)' }
    const visible = { opacity: 1, transform: 'none' }
    const label = header.querySelector('.oi-caption'),
      number = header.querySelector('.oi-value')
    if (!sliding) {
      run(row, [{ opacity: 0 }, { opacity: 0 }])
      const titleFrames = [
        { color: 'var(--muted)', fontWeight: 400 },
        { color: 'var(--action)', fontWeight: 620 }
      ]
      const valueFrames = [{ color: 'var(--ink)' }, { color: 'var(--action)' }]
      run(label, opening ? titleFrames : titleFrames.reverse())
      run(number, opening ? valueFrames : valueFrames.reverse())
    }
    if (opening) {
      run(back, [dock, expanded])
      run(
        stack,
        [
          { opacity: 1, transform: 'none' },
          { opacity: 0, transform: 'translateY(-3px) scale(.85)' }
        ],
        ms * 0.5
      )
      run(
        handle,
        [{ opacity: 0 }, { opacity: getComputedStyle(handle).opacity }],
        ms * 0.44,
        ms * 0.48
      )
      run(deck, [packed, visible], ms * 0.66, ms * 0.15)
    } else {
      if (sliding) {
        const { axis, sign, offset } = exit
        const extent = axis === 'x' ? viewport.width : viewport.height
        run(
          layer,
          [
            { transform: translateOffice(axis, offset) },
            { transform: translateOffice(axis, sign * (extent + 12)) }
          ],
          ms * 0.87
        )
        run(row, [{ backgroundColor: 'var(--hover)' }, { backgroundColor: 'var(--surface)' }], ms)
        run(layer, [{ opacity: 1 }, { opacity: 0 }], ms * 0.32, ms * 0.68)
      } else {
        run(back, [from.header, dock])
        run(layer, [{ backgroundColor: 'var(--surface)' }, { backgroundColor: 'var(--surface)' }])
        run(stack, [from.stack, { opacity: 1, transform: 'none' }], ms * 0.68)
        run(
          handle,
          [
            { ...from.handle, transform: 'scaleX(1)' },
            { opacity: 0, transform: 'scaleX(.24)' }
          ],
          ms * 0.34
        )
      }
      run(deck, [from.body, packed], ms * 0.63)
    }
    mask.finished.then(
      () => {
        if (!parts.has(mask)) return
        cancel()
        complete?.()
      },
      () => {}
    )
  }
  return { cancel, exchange }
}
