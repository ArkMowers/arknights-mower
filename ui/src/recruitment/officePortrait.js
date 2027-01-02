const fallback = '#a188d8'

// 用邻近色相共同投票，降低透明边缘、灰色和肤色的权重。
export function portraitTint(image) {
  try {
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = 64
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return fallback
    ctx.drawImage(image, 0, 0, 64, 64)
    return dominantHue(ctx.getImageData(0, 0, 64, 64).data)
  } catch {
    return fallback
  }
}

export function dominantHue(rgba) {
  const bins = Array.from({ length: 36 }, () => ({ weight: 0, x: 0, y: 0, c: 0 }))
  for (let i = 0; i < rgba.length; i += 4) {
    const a = rgba[i + 3] / 255
    if (a < 0.42) continue
    const r = rgba[i] / 255,
      g = rgba[i + 1] / 255,
      b = rgba[i + 2] / 255
    const high = Math.max(r, g, b),
      low = Math.min(r, g, b),
      chroma = high - low,
      lum = (high + low) / 2
    if (chroma < 0.052 || lum < 0.105 || lum > 0.91) continue
    let h = high === r ? (g - b) / chroma : high === g ? (b - r) / chroma + 2 : (r - g) / chroma + 4
    h = (h * 60 + 360) % 360
    const warmFace = h < 42 && h > 3 && lum > 0.59 && chroma < 0.34
    const weight = a * a * Math.pow(chroma, 0.95) * Math.min(1, lum * 3) * (warmFace ? 0.13 : 1)
    const angle = (h * Math.PI) / 180
    for (let j = -2; j <= 2; j++) {
      const k = (Math.round(h / 10) + j + 36) % 36,
        bin = bins[k]
      const w = weight * [1, 0.72, 0.28][Math.abs(j)]
      bin.weight += w
      bin.x += w * Math.cos(angle)
      bin.y += w * Math.sin(angle)
      bin.c += w * chroma
    }
  }
  const best = bins.reduce((a, b) => (a.weight >= b.weight ? a : b))
  if (best.weight < 0.5) return fallback
  const hue = Math.round(((Math.atan2(best.y, best.x) * 180) / Math.PI + 360) % 360)
  const sat = Math.round(Math.max(50, Math.min(74, 43 + (best.c / best.weight) * 62)))
  return 'hsl(' + hue + ' ' + sat + '% 59%)'
}
