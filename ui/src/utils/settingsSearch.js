const equivalentTerms = [
  ['深色', '暗色'],
  ['浅色', '亮色'],
  ['公招', '公开招募'],
  ['肉鸽', '集成战略'],
  ['触摸', '触控']
]

function normalize(value) {
  let normalized = String(value ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/\s+/g, '')
  for (const [alias, term] of equivalentTerms) normalized = normalized.replaceAll(alias, term)
  return normalized
}

export function matchesSettingsSearch(query, ...sources) {
  const words = String(query ?? '')
    .normalize('NFKC')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
  const haystack = normalize(sources.flat().join(' '))
  return words.every((word) => haystack.includes(normalize(word)))
}
