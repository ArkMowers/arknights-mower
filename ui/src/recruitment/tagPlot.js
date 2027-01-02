import { dateLabel } from './tagStatistics'
import { durationMs, reduced } from './useTagMotion'

export function axesFor(W, H, metric, series, days, detail = false) {
  const last = days.length - 1,
    rate = metric === 'rate' && !detail
  const max = series.reduce((max, line) => Math.max(max, ...(detail ? line.raw : line.points)), 0)
  const count = H < 160 ? 3 : !detail && metric === 'daily' ? 5 : 4
  const steps = rate
    ? [5, 10, 20, 25, 50]
    : [1, 2, 3, 4, 5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 125, 150, 200]
  const target = max ? max * (rate || detail ? 1 : 1.028) : 1
  const step = steps.find((n) => n * count >= target) || Math.ceil(target / (count * 100)) * 100
  const ticksNeeded = Math.ceil(target / step)
  // 低频标签一天出现一次时也保留整数刻度，避免单次记录占满整张图。
  const cap = detail
    ? Math.max(ticksNeeded, H < 160 ? 2 : 4) * step
    : Math.min(rate ? 100 : Infinity, ticksNeeded * step)
  const inset = detail ? Math.min(16, ((W - 68) / days.length) * 0.45) : 0
  const left = (rate ? 42 : cap >= 100 ? 34 : cap >= 10 ? 26 : 20) + inset,
    right = W - (detail ? 42 : 20) - inset,
    top = 11,
    base = H - 26
  const dx = (right - left) / Math.max(1, last)
  const x = (i) => (last ? left + dx * i : (left + right) / 2)
  const yCount = (n) => base - ((base - top) * n) / cap
  // 详情左轴为出现次数，右轴为当天出现率。两条轴共用日期和基线。
  const peak = detail ? Math.max(0, ...series[0].points) : 0
  const percentCap = [10, 20, 40, 60, 80, 100].find((limit) => limit >= peak) ?? 100
  const y = detail ? (n) => base - ((base - top) * n) / percentCap : yCount
  const percentages = detail
    ? (H < 120 ? [0, 1] : [0, 0.5, 1]).map((p) => ({
        py: y(p * percentCap),
        label: p * percentCap + '%'
      }))
    : []
  const horizontal = []
  for (let i = 0; i <= Math.round(cap / step); i++) {
    const n = step * i,
      py = yCount(n)
    horizontal.push({ py, label: n + (rate ? '%' : '') })
  }
  const ticks = last ? [0, last] : [0],
    spacing = W < 400 ? 48 : W < 640 ? 61 : 74
  for (let i = 1; i < last; i++) {
    const d = new Date(days[i].date)
    const use =
      days.length <= 10
        ? i % (W < 400 ? 2 : 1) === 0
        : days.length <= 35
          ? d.getUTCDay() === 1
          : d.getUTCDate() === 1 || (W > 680 && d.getUTCDate() === 15)
    if (use && ticks.every((k) => Math.abs(k - i) * dx >= spacing)) ticks.push(i)
  }
  const vertical = ticks
    .sort((a, b) => a - b)
    .map((i) => ({ x: x(i), label: dateLabel(days[i].date) }))
  return {
    base,
    left,
    right,
    top,
    x,
    y,
    yCount,
    dx,
    horizontal,
    percentages,
    vertical,
    last,
    inset
  }
}
export function tracePath(points, scale) {
  const { base, x, y, dx } = scale
  let d = '',
    area = ''
  const dots = []
  const slope = (i) => {
    const a = points[i - 1],
      b = points[i],
      c = points[i + 1]
    if (a == null) return c == null ? 0 : c - b
    if (c == null) return b - a
    const l = b - a,
      r = c - b
    return l * r > 0 ? (2 * l * r) / (l + r) : 0
  }
  points.forEach((n, i) => {
    if (n == null) return
    const prev = points[i - 1],
      next = points[i + 1],
      xx = x(i),
      yy = y(n)
    const cmd =
      prev == null
        ? 'M' + xx + ' ' + yy
        : 'C' +
          (x(i - 1) + dx / 3) +
          ' ' +
          y(prev + slope(i - 1) / 3) +
          ' ' +
          (xx - dx / 3) +
          ' ' +
          y(n - slope(i) / 3) +
          ' ' +
          xx +
          ' ' +
          yy
    d += cmd
    area += prev == null ? 'M' + xx + ' ' + base + 'L' + xx + ' ' + yy : cmd
    if (next == null) area += 'L' + xx + ' ' + base + 'Z'
    if (prev == null && next == null) dots.push({ x: xx, y: yy })
  })
  return { d, area, dots }
}
export function columns(points, scale) {
  const { base, x, yCount, dx } = scale
  const width = Math.min(20, dx * 0.66)
  return points
    .map((n, i) => {
      if (!n) return null
      const h = base - yCount(n)
      return { x: x(i) - width / 2, y: yCount(n), width, h, rx: Math.min(h / 2, 4, width / 2) }
    })
    .filter(Boolean)
}

const geometry = /[-+]?(?:[0-9]*[.])?[0-9]+(?:[eE][-+]?[0-9]+)?/g
function coordinateTween(el, attribute, from, to) {
  if (from === to) return null
  const start = from.match(geometry)?.map(Number) || []
  const end = to.match(geometry)?.map(Number) || []
  const pieces = to.split(geometry)
  if (!start.length || start.length !== end.length) return null
  return (p) => {
    if (p === 1) {
      el.setAttribute(attribute, to)
      return
    }
    let text = pieces[0]
    for (let i = 0; i < end.length; i++)
      text += Math.round(100 * (start[i] + (end[i] - start[i]) * p)) / 100 + pieces[i + 1]
    el.setAttribute(attribute, text)
  }
}
export function glide(node, previous, targets, morph) {
  cancelAnimationFrame(node.tween)
  if (reduced() || !targets.length) return
  const interpolate = [],
    blend = [],
    retiring = []
  const parent = targets[0].parentNode
  const old = new Map(previous.map((g) => [g.dataset.ink || g.dataset.exitInk || 'single', g]))
  for (const g of targets) {
    const key = g.dataset.ink || 'single'
    const before = old.get(key)
    const compatible =
      morph &&
      before &&
      !g.querySelector('rect') &&
      before.children.length === g.children.length &&
      [...g.children].every(
        (part, i) =>
          part.tagName === before.children[i].tagName &&
          (part.tagName !== 'path' ||
            part.getAttribute('d').replace(/[^MCLZ]/g, '') ===
              before.children[i].getAttribute('d').replace(/[^MCLZ]/g, ''))
      )
    if (!compatible) {
      blend.push([g, 0, 1])
      continue
    }
    old.delete(key)
    const opacity = Number(before.style.opacity || 1)
    if (opacity < 1) blend.push([g, opacity, 1])
    ;[...g.children].forEach((part, i) => {
      for (const attr of part.tagName === 'path'
        ? ['d']
        : part.tagName === 'rect'
          ? ['x', 'y', 'width', 'height', 'rx']
          : ['cx', 'cy']) {
        const fn = coordinateTween(
          part,
          attr,
          before.children[i].getAttribute(attr),
          part.getAttribute(attr)
        )
        if (fn) interpolate.push(fn)
      }
    })
  }
  for (const g of old.values()) {
    const opacity = Number(g.style.opacity || 1)
    if (g.dataset.ink) g.dataset.exitInk = g.dataset.ink
    g.removeAttribute('data-ink')
    g.setAttribute('class', 'departing')
    g.setAttribute('aria-hidden', 'true')
    parent.insertBefore(g, targets[0])
    blend.push([g, opacity, 0])
    retiring.push(g)
  }
  if (!blend.length && !interpolate.length) return
  const at = performance.now(),
    duration = durationMs
  function paint(now) {
    if (!node.isConnected) return
    const t = Math.min(1, Math.max(0, (now - at) / duration))
    const p = 1 - (1 - t) ** 4 * (1 + 3 * t)
    const fade = 1 - (1 - Math.min(1, t * 1.48)) ** 3
    for (const fn of interpolate) fn(p)
    for (const [g, a, b] of blend) g.style.opacity = a + (b - a) * fade
    if (t < 1) node.tween = requestAnimationFrame(paint)
    else {
      retiring.forEach((g) => g.remove())
      for (const [g] of blend) g.style.removeProperty('opacity')
    }
  }
  paint(at)
}
