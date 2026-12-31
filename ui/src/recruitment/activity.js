// 每日统计、招募结果和标签记录都按北京时间划分。
export function recruitmentDay(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return null
  const date = new Date((seconds + 8 * 3600) * 1000)
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 10) : null
}

export const ACTIVITY_METRICS = [
  {
    key: 'results',
    topic: 'results',
    label: '获得干员',
    short: '获得',
    unit: '名',
    hint: '按天查看获得的干员数量，重复获得也计入总数'
  },
  {
    key: 'starts',
    topic: 'usage',
    label: '开始招募',
    short: '招募',
    unit: '次',
    hint: '按开始招募的日期统计。开始招募和获得干员可能在不同日期。'
  },
  {
    key: 'four_plus_groups',
    topic: 'quality',
    label: '四星及以上保底',
    short: '四星及以上保底',
    unit: '组',
    hint: '一组标签中，只要有一种组合能保底获得四星及以上干员，就计为一组。'
  },
  {
    key: 'refreshes',
    topic: 'refresh',
    label: '标签刷新',
    short: '刷新',
    unit: '次',
    hint: '按天查看成功刷新标签的次数'
  }
]

// 优先展示最近一次获得干员的日期。没有招募结果时仍可按日查看其他记录。
export function selectedDay(days, date) {
  return (
    days.find((day) => day.date === date) ||
    days.findLast((day) => day.results > 0) ||
    days.findLast((day) => day.starts || day.tag_groups || day.refreshes) ||
    days.at(-1)
  )
}

export function dayReadout(day) {
  if (!day) return ''
  return [
    day.date,
    ...ACTIVITY_METRICS.filter(({ key }) => Number.isInteger(day[key])).map(
      ({ key, label, unit }) => `${label} ${day[key]} ${unit}`
    ),
    day.top && `高级资深干员 ${day.top} 组`,
    day.senior && `资深干员 ${day.senior} 组`
  ]
    .filter(Boolean)
    .join(' · ')
}

export function dayHireQuery(date, filters = {}) {
  const midnight = Date.parse(`${date}T00:00:00+08:00`) / 1000
  const start = Math.max(0, midnight, filters.start ?? 0)
  const end = Math.min(midnight + 86400, filters.end ?? Infinity)
  if (!Number.isFinite(start) || start >= end) return null
  return { kind: 'result_observed', start, end, ...(filters.slot ? { slot: filters.slot } : {}) }
}

// 凭证明细只包含绑定账号近期的招募结果。补查其他记录时沿用每日统计的星级和事件条件。
export function dayHires(details, events, query) {
  if (!query || !events?.length) return details
  const hires = [...details]
  const seen = new Set(details.map((item) => item.event_id).filter(Boolean))
  for (const row of events) {
    if (
      row.kind !== query.kind ||
      !Number.isFinite(row.occurred_at) ||
      row.occurred_at < query.start ||
      row.occurred_at >= query.end ||
      (query.slot && row.slot !== query.slot) ||
      seen.has(row.event_id)
    )
      continue
    const { name, stars, char_id } = row.payload || {}
    if (!name || !Number.isInteger(stars) || stars < 1 || stars > 6) continue
    if (row.event_id) seen.add(row.event_id)
    hires.push({
      event_id: row.event_id,
      occurred_at: row.occurred_at,
      slot: row.slot,
      name,
      stars,
      char_id
    })
  }
  return hires.sort((a, b) => b.occurred_at - a.occurred_at)
}

export function dayEvidence(stats, date) {
  const results = (stats.rewards?.details || [])
    .filter(
      (item) =>
        item?.name &&
        recruitmentDay(item.occurred_at) === date &&
        (!stats.filters?.slot || item.slot === stats.filters.slot)
    )
    .toSorted((a, b) => b.occurred_at - a.occurred_at)
  const seen = new Set()
  const groups = []
  for (const row of stats.rare || []) {
    for (const record of row.records || []) {
      const at = record.occurred_at ?? record.observed_at
      if (
        recruitmentDay(at) !== date ||
        !record.tags?.length ||
        (stats.filters?.slot && record.slot !== stats.filters.slot)
      )
        continue
      // 高级资深干员和资深干员可以出现在同一组。
      const key = record.tag_group_id || [at, record.slot, ...record.tags].join('|')
      if (seen.has(key)) continue
      seen.add(key)
      groups.push({ ...record, at, key })
    }
  }
  groups.sort((a, b) => b.at - a.at)
  return { results, groups }
}
