import { calculateRecruitCombinations, POOL_TAG_GROUPS } from './calculator'

export const selectionLimit = 5

export function normalizeTags(tags) {
  const names = (tags ?? []).map((t) => (typeof t === 'string' ? t : t?.tag))
  return [...new Set(names.filter((t) => typeof t === 'string' && t.trim()))].slice(
    0,
    selectionLimit
  )
}

const careers = {
  先锋干员: 'pioneer',
  近卫干员: 'warrior',
  重装干员: 'tank',
  狙击干员: 'sniper',
  术师干员: 'caster',
  医疗干员: 'medic',
  辅助干员: 'support',
  特种干员: 'special'
}
const colors = { 4: 'violet', 5: 'veteran', 6: 'elite' }
const tagInfo = new Map()
export const tagGroups = POOL_TAG_GROUPS.map((group) => {
  const tags = group.tags.map((tag) => {
    const min = calculateRecruitCombinations([tag]).find(
      (row) => row.mode === '9h'
    )?.guaranteedStars
    const color = tag === '支援机械' ? 'mechanical' : colors[min] || 'basic'
    const cls = careers[tag] ? [color, 'career', 'prof-' + careers[tag]] : [color]
    const priority = tag === '支援机械' ? 7 : min >= 4 ? min : 0
    tagInfo.set(tag, cls)
    return { tag, cls, priority, label: min >= 4 ? `${tag}，常规招募标签保留时最低${min}星` : tag }
  })
  if (['profession', 'ability'].includes(group.key))
    tags.sort((a, b) => b.priority - a.priority || a.tag.localeCompare(b.tag, 'zh-CN'))
  return { ...group, tags }
})
export const tagAppearance = (tag) => tagInfo.get(tag) || ['basic']

// 同一名单的不同选法共用一组头像。时长或标签保留条件不同的组合分开展示。
export function groupCombinations(combos) {
  const groups = new Map()
  for (const combo of combos) {
    const key = [combo.mode, combo.sureLock, ...combo.candidates.map((o) => o.charId)].join(':')
    if (!groups.has(key))
      groups.set(key, {
        key,
        choices: [],
        candidates: combo.candidates,
        stars: combo.guaranteedStars
      })
    groups.get(key).choices.push(combo)
  }
  return [...groups.values()]
}

export function byRarity(candidates, sort, target) {
  const rows = new Map()
  for (const op of candidates) {
    if (!rows.has(op.stars)) rows.set(op.stars, [])
    rows.get(op.stars).push(op)
  }
  const potential = (op) => (op.unowned ? 0 : op.potential)
  return [...rows]
    .sort(([a], [b]) => a - b)
    .map(([stars, people]) => {
      if (sort) {
        const order = sort === 1 ? 1 : -1
        people.sort((a, b) => {
          const l = potential(a),
            r = potential(b)
          if (l == null || r == null) return Number(l == null) - Number(r == null)
          return order * (l - r)
        })
      } else if (target) {
        people.sort((a, b) => Number(b.charId === target) - Number(a.charId === target))
      }
      return { stars, people }
    })
}
