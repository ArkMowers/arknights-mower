/**
 * 公开招募 tag 的分类与展示辅助。
 * 分类只用于界面分组和票签配色，不参与统计口径计算。
 */

export const RARE_TAGS = Object.freeze(['高级资深干员', '资深干员', '支援机械'])

/** 资质标签：与稀有样式分开，新手只参与分组，不使用稀有金墨。 */
export const QUALIFICATION_TAGS = Object.freeze(['高级资深干员', '资深干员', '新手'])

export const RARE_TAG_SHORT = Object.freeze({
  高级资深干员: '高资',
  资深干员: '资深',
  支援机械: '小车'
})

export const TAG_CATEGORIES = Object.freeze([
  { key: 'qualification', label: '资质', order: 0 },
  { key: 'profession', label: '职业', order: 1 },
  { key: 'position', label: '位置', order: 2 },
  { key: 'ability', label: '词缀', order: 3 }
])

const PROFESSION_TAGS = new Set([
  '先锋干员',
  '近卫干员',
  '狙击干员',
  '重装干员',
  '医疗干员',
  '辅助干员',
  '术师干员',
  '特种干员'
])
const POSITION_TAGS = new Set(['近战位', '远程位'])
const QUALIFICATION_SET = new Set(QUALIFICATION_TAGS)

/**
 * 记录里出现过的全部 tag。统计接口通常会返回所有已知 tag，
 * 这里作为空数据或离线夹具缺项时的兜底展示顺序。
 */
export const KNOWN_TAGS = Object.freeze([
  '高级资深干员',
  '资深干员',
  '支援机械',
  '新手',
  '先锋干员',
  '近卫干员',
  '狙击干员',
  '重装干员',
  '医疗干员',
  '辅助干员',
  '术师干员',
  '特种干员',
  '近战位',
  '远程位',
  '输出',
  '生存',
  '防护',
  '治疗',
  '支援',
  '费用回复',
  '群攻',
  '减速',
  '削弱',
  '位移',
  '召唤',
  '控场',
  '爆发',
  '快速复活',
  '元素'
])

export function isRareTag(tag) {
  return RARE_TAGS.includes(tag)
}

export function rareShortName(tag) {
  return RARE_TAG_SHORT[tag] || tag
}

/** 返回 tag 的分类 key：qualification / profession / position / ability。 */
export function tagCategory(tag) {
  if (QUALIFICATION_SET.has(tag)) return 'qualification'
  if (PROFESSION_TAGS.has(tag)) return 'profession'
  if (POSITION_TAGS.has(tag)) return 'position'
  return 'ability'
}

export function tagCategoryLabel(tag) {
  return TAG_CATEGORIES.find((item) => item.key === tagCategory(tag))?.label || 'tag'
}

/** 把 tag 按分类分组并保持稳定顺序；组内按名称排序，稀有标签 排最前。 */
export function groupTagsByCategory(tags) {
  const byKey = new Map(TAG_CATEGORIES.map((item) => [item.key, []]))
  for (const tag of tags) {
    const category = tagCategory(tag)
    if (!byKey.has(category)) byKey.set(category, [])
    byKey.get(category).push(tag)
  }
  return TAG_CATEGORIES.map((category) => ({
    ...category,
    tags: byKey.get(category.key).sort((left, right) => left.localeCompare(right, 'zh-CN'))
  })).filter((category) => category.tags.length)
}

/** 给出 tag 的稳定展示顺序：稀有在前，再按分类与名称。 */
export function tagSortKey(tag) {
  const category = TAG_CATEGORIES.find((item) => item.key === tagCategory(tag))
  return [category?.order ?? 9, isRareTag(tag) ? 0 : 1, tag]
}

export function sortTags(tags) {
  return [...tags].sort((left, right) => {
    const a = tagSortKey(left)
    const b = tagSortKey(right)
    if (a[0] !== b[0]) return a[0] - b[0]
    return left.localeCompare(right, 'zh-CN')
  })
}
