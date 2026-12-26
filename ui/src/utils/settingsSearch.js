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
  for (const [alias, term] of equivalentTerms) {
    if (normalized.includes(alias)) normalized = normalized.replaceAll(alias, term)
  }
  return normalized
}

export function settingsSearchText(...sources) {
  return normalize(sources.flat().join(' '))
}

export function createSettingsMatcher(query) {
  const words = String(query ?? '')
    .normalize('NFKC')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map(normalize)
  return (text) => words.every((word) => text.includes(word))
}

export function matchesSettingsSearch(query, ...sources) {
  return createSettingsMatcher(query)(settingsSearchText(...sources))
}
