import { clamp } from './tagStatistics'
const frequency = (n, total) => Math.pow(Math.min(1, (n / Math.max(1, total)) * 1.85), 1.07)
export function arrangeCloud(W, H, rows, total, coarse) {
  const wide = W / H > 1.15
  const area = Math.sqrt(W * H)
  const touchSize = coarse ? Math.min(44, (area * 0.55) / Math.sqrt(Math.max(1, rows.length))) : 0
  const low = clamp(area * 0.026, 14, 17)
  const high = Math.min(W * 0.156, area * 0.126, 82)
  const gapX = clamp(W * 0.018, 9, 20),
    gapY = clamp(H * 0.028, 9, 16)
  const places = wide
    ? [
        [0.49, 0.48],
        [0.284, 0.57],
        [0.69, 0.585],
        [0.62, 0.29],
        [0.37, 0.27],
        [0.52, 0.695]
      ]
    : [
        [0.46, 0.48],
        [0.58, 0.36],
        [0.73, 0.54],
        [0.32, 0.61],
        [0.3, 0.3],
        [0.56, 0.71]
      ]
  const angle = 2.39996323
  const fixed = rows.map(({ tag, n }, index) => {
    const theta = index * angle + 0.47
    const r = 0.455 * Math.sqrt((index + 0.25) / rows.length)
    const [u, v] = places[index] || [0.5 + Math.cos(theta) * r, 0.5 + Math.sin(theta) * r]
    const score = frequency(n, total)
    return { tag, n, u, v, score, index }
  })
  function pack(scale, spacer) {
    const all = fixed.map((word) => {
      const font = Math.round(10 * (low + (high - low) * word.score * scale)) / 10
      const w = Math.max(touchSize, Math.ceil(word.tag.length * font + gapX * spacer))
      const h = Math.max(touchSize, Math.ceil(font * 1.145 + gapY * spacer))
      return { ...word, font, w, h }
    })
    all.sort((a, b) => (a.index < 4 || b.index < 4 ? a.index - b.index : b.w * b.h - a.w * a.h))
    const placed = []
    for (const word of all) {
      const { w, h, u, v } = word
      if (w > W || h > H) return null
      const targetX = clamp(u * W - w / 2, 0, W - w),
        targetY = clamp(v * H - h / 2, 0, H - h)
      const xs = [targetX, 0, W - w]
      for (const p of placed) xs.push(p.x - w, p.x + p.w)
      let best = null,
        penalty = Infinity
      for (const x of xs) {
        if (x < -0.01 || x + w > W + 0.01) continue
        const dx = (x - targetX) / W
        if (dx * dx > penalty) continue
        const intervals = placed.filter((p) => x + w > p.x + 0.01 && x < p.x + p.w - 0.01)
        const ys = [targetY, 0, H - h]
        for (const p of intervals) ys.push(p.y - h, p.y + p.h)
        for (const y of ys) {
          if (y < -0.01 || y + h > H + 0.01) continue
          const dy = (y - targetY) / H
          const d = dx * dx + dy * dy
          if (d >= penalty || intervals.some((p) => y + h > p.y + 0.01 && y < p.y + p.h - 0.01))
            continue
          penalty = d
          best = { ...word, x, y }
        }
      }
      if (!best) return null
      placed.push(best)
    }
    return placed
  }
  for (const factor of [
    1, 0.95, 0.9, 0.85, 0.8, 0.75, 0.7, 0.65, 0.6, 0.55, 0.5, 0.44, 0.37, 0.3, 0.2, 0
  ]) {
    const result = pack(factor, Math.max(0.45, Math.sqrt(factor)))
    if (result) return result
  }
  return []
}
