/**
 * 公招页面共享的展示格式化：只做显示转换，不改变统计口径。
 */
import { itemIconUrl as depotItemIconUrl } from '@/utils/itemIconUrl'
import { publicAsset } from '@/utils/publicAsset'
import { formatDuration, formatTime, slotStates } from './overview'
import { number, percent } from './statistics'

export { formatDuration, formatTime, number, percent, slotStates }

export const DASH = '—'

/** 未知或缺失值显示为破折号，明确记录到的 0 仍显示 0。 */
export function valueOrDash(value, formatter = (input) => String(input)) {
  return value === null || value === undefined ? DASH : formatter(value)
}

export function countText(value) {
  return valueOrDash(value, (input) => number(input))
}

export function rateText(value) {
  return valueOrDash(value, (input) => percent(input))
}

export function rangeText(range, unit = '') {
  if (!range || !Number.isFinite(range.min) || !Number.isFinite(range.max)) return DASH
  return range.min === range.max
    ? `${number(range.min)}${unit}`
    : `${number(range.min)}–${number(range.max)}${unit}`
}

/** 星级写作 6★，与页面其他位置的星级写法一致。 */
export function starsText(stars) {
  return Number.isInteger(stars) && stars > 0 && stars <= 6 ? `${stars}★` : DASH
}

export function starColor(stars) {
  return Number.isInteger(stars) && stars >= 1 && stars <= 6
    ? `var(--rc-star-${stars})`
    : 'var(--rc-muted)'
}

const RARE_TAG_STARS = new Map([
  ['高级资深干员', 6],
  ['资深干员', 5]
])

/**
 * 稀有标签按保底星级着色：高级资深干员 6★，资深干员 5★。支援机械的 1★ 星级色接近灰色，
 * 容易被看成不可选的标签，所以只加粗、不着色。
 */
export function rareTagStyle(tag) {
  const stars = RARE_TAG_STARS.get(tag)
  return stars ? { color: starColor(stars) } : null
}

/** 招募时长：9 小时、3 小时 50 分。 */
export function durationText(minutes) {
  if (!Number.isInteger(minutes) || minutes <= 0) return '时长未记录'
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return `${hours ? `${hours} 小时` : ''}${hours && rest ? ' ' : ''}${rest ? `${rest} 分` : ''}`
}

/** 秒数 → hh:mm:ss；负数返回 null，由调用方决定显示什么。 */
export function countdownText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return null
  const total = Math.floor(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  return [hours, minutes, secs].map((part) => String(part).padStart(2, '0')).join(':')
}

/** 公招位剩余时间按小时和分钟显示，例如「5:59」。不足一分钟按一分钟计。 */
export function dialText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return null
  const minutes = Math.ceil(seconds / 60)
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, '0')}`
}

/** 秒级时间戳 → 「19:25」（Asia/Shanghai）；无效值返回 null。 */
export function clockTime(at, withSeconds = false) {
  if (typeof at !== 'number' || !Number.isFinite(at) || at < 0) return null
  return new Date(at * 1000).toLocaleTimeString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    second: withSeconds ? '2-digit' : undefined,
    hour12: false
  })
}

export function avatarUrl(name) {
  return name ? publicAsset(`/avatar/${encodeURIComponent(name)}.webp`) : null
}

export function itemIconUrl(name) {
  return depotItemIconUrl(name) || null
}

/** 把秒级时间戳格式化为「10-29 18:39」；无效值返回 null。 */
export function shortTime(at) {
  if (typeof at !== 'number' || !Number.isFinite(at) || at < 0) return null
  return new Date(at * 1000).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false
  })
}

/** 把秒级时间戳格式化为「2026-10-29」。 */
export function dateText(at) {
  if (typeof at !== 'number' || !Number.isFinite(at) || at < 0) return null
  return new Date(at * 1000).toLocaleDateString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit'
  })
}

/** 事件时间线按 Asia/Shanghai 自然日分组。 */
export function groupByDay(rows, key = 'occurred_at') {
  const groups = []
  for (const row of rows) {
    const at = row?.[key]
    const date = typeof at === 'number' && Number.isFinite(at) ? dateText(at) : null
    const current = groups.at(-1)
    if (current && current.date === date) current.rows.push(row)
    else groups.push({ date, rows: [row] })
  }
  return groups
}

/** 组合键：tag 集合排序后拼接，用于本地选中匹配。 */
export function comboKey(tags) {
  return [...(tags || [])].sort((left, right) => left.localeCompare(right, 'zh-CN')).join('|')
}

/** 在待处理记录的组合里找到与所选 tag 集合完全一致的组合。 */
export function findCombination(combinations, selectedTags) {
  const key = comboKey(selectedTags)
  return (combinations || []).find((combo) => comboKey(combo.tags) === key) || null
}

/** 推荐组合：优先使用 Mower 原本会选的组合，否则取保底星级最高的组合。 */
export function preferredCombination(item) {
  if (!item) return null
  if (item.recommended) return item.recommended
  const combos = [...(item.combinations || [])]
  combos.sort(
    (left, right) =>
      (right.stars ?? 0) - (left.stars ?? 0) || (left.tags || []).length - (right.tags || []).length
  )
  return combos[0] || null
}

/** 组合候选去重后按星级降序，供头像预览。 */
export function combinationCandidates(combo, limit = 12) {
  const seen = new Set()
  const rows = []
  for (const candidate of combo?.candidates || []) {
    const key = candidate?.char_id || candidate?.name
    if (!key || seen.has(key)) continue
    seen.add(key)
    rows.push(candidate)
    if (rows.length >= limit) break
  }
  return rows
}

/** 事件条目对应的视图分类。 */
export function eventCategory(kind) {
  if (kind === 'tags_observed') return 'tags'
  if (kind === 'result_observed' || kind === 'result_reobserved') return 'results'
  if (kind === 'refresh_requested' || kind === 'refresh_confirmed') return 'refresh'
  if (kind === 'start_requested' || kind === 'start_confirmed' || kind === 'start_observed')
    return 'starts'
  if (kind === 'decision') return 'manual'
  return 'other'
}
