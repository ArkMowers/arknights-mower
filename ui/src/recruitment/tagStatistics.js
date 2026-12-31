import { KNOWN_TAGS, TAG_CATEGORIES, tagCategory } from './tags'

export const sources = {
  after_collection: '收取后',
  after_refresh: '刷新后',
  first_seen: '初次读取时已有',
  unknown: '来源未知'
}
export const hints = {
  收取后: '收取干员后，Mower 在这个公招位读到的标签',
  刷新后: '确认刷新成功后，Mower 在这个公招位读到的标签',
  初次读取时已有: 'Mower 第一次读取该公招位时就看到了这些标签，生成时间未知',
  来源未知: '无法确认这批标签是怎样出现的'
}

const jade = {
  近战位: '#087a58',
  远程位: '#386a84',
  输出: '#149477',
  近卫干员: '#57847c',
  生存: '#355e66',
  费用回复: '#44868e',
  先锋干员: '#487694',
  重装干员: '#637983',
  治疗: '#128963',
  术师干员: '#597857',
  狙击干员: '#4b796f',
  防护: '#5888a0',
  医疗干员: '#367466',
  辅助干员: '#71825c',
  特种干员: '#48718b',
  减速: '#3b766e',
  群攻: '#6f8049',
  支援: '#55858c',
  快速复活: '#508070',
  控场: '#686f89',
  削弱: '#687d83',
  位移: '#5b7d93',
  爆发: '#607557',
  召唤: '#627a83',
  元素: '#387d8b',
  新手: '#687f79',
  支援机械: '#a26d2e',
  资深干员: '#ac631d',
  高级资深干员: '#b3611d'
}

const ink = {
  近战位: '#09946b',
  远程位: '#4681dd',
  输出: '#dc843a',
  近卫干员: '#9564ce',
  生存: '#ce607d',
  费用回复: '#159bb9',
  先锋干员: '#85a33c',
  重装干员: '#735fe0',
  治疗: '#288d8d',
  术师干员: '#c4982a',
  狙击干员: '#d56142',
  防护: '#5175ac',
  医疗干员: '#b255a0',
  辅助干员: '#a66a42',
  特种干员: '#507e50',
  减速: '#479bd7',
  群攻: '#4ba781',
  支援: '#8d68a9',
  快速复活: '#cc6961',
  控场: '#547a9a',
  削弱: '#aa684c',
  位移: '#c680ad',
  爆发: '#5961b2',
  召唤: '#758f42',
  元素: '#16768a',
  支援机械: '#897a54',
  新手: '#9470a1',
  资深干员: '#ce9b4b',
  高级资深干员: '#c85b15'
}

export const inkOf = (tag) => {
  const color = Object.hasOwn(ink, tag) ? ink[tag] : '#547a9a'
  return `color-mix(in srgb, ${color} var(--tag-ink-weight), #fff)`
}
export function tagColor(tag, compared) {
  if (compared.includes(tag)) return 'color-mix(in srgb,' + inkOf(tag) + ' 89%,var(--ink))'
  const c = Object.hasOwn(jade, tag) ? jade[tag] : '#507e70'
  const word = `color-mix(in srgb, ${c} var(--tag-word-weight), var(--ink))`
  return compared.length ? 'color-mix(in srgb,' + word + ' 80%,var(--sub))' : word
}
export const metrics = { daily: '每日次数', rate: '每日出现率', total: '累计次数' }
export const clamp = (v, a, b) => Math.max(a, Math.min(v, b))
export const pct = (a, b) => (b ? ((a / b) * 100).toFixed(1).replace(/\.0$/, '') + '%' : '—')
export const dateLabel = (date) => date.slice(5).replace('-', '/')
export function stamp(at) {
  if (!Number.isFinite(at)) return ['—', '']
  const iso = new Date((at + 28800) * 1000).toISOString()
  return [dateLabel(iso.slice(0, 10)), iso.slice(11, 16)]
}

export function tagRows(stats) {
  const actual = new Map((stats.tags || []).filter((r) => r.tag).map((r) => [r.tag, r]))
  const rare = new Map(stats.rare?.map((r) => [r.tag, r]))
  const all = new Set([...KNOWN_TAGS, ...actual.keys()])
  return Array.from(all, (tag) => {
    const row = actual.get(tag) ?? rare.get(tag)
    return {
      ...row,
      tag,
      n: row?.count ?? 0,
      category: tagCategory(tag),
      records: rare.get(tag)?.records ?? row?.records ?? []
    }
  }).sort((a, b) => b.n - a.n)
}
export function tagGroups(rows) {
  return TAG_CATEGORIES.map((category) => ({
    ...category,
    items: rows
      .filter((row) => row.category === category.key)
      .sort((a, b) => KNOWN_TAGS.indexOf(a.tag) - KNOWN_TAGS.indexOf(b.tag))
  }))
}
export function peers(pairs, tag) {
  return (pairs || [])
    .filter((r) => r.tags.includes(tag) && r.count)
    .map((r) => ({ tag: r.tags.find((name) => name !== tag), n: r.count }))
    .sort((a, b) => b.n - a.n)
    .slice(0, 4)
}

// 保留北京时间的空缺日期。主页的 90 天趋势与更早的标签记录在这里衔接。
export function tagDays(stats) {
  const daily = stats.daily?.days || []
  const older = stats.tag_history?.earlier_days ?? {}
  const dates = Object.keys(older).sort()
  const result = []
  const day = 86400000
  if (dates.length && daily.length) {
    const end = Date.parse(daily[0].date)
    const start = Math.max(end - 3570 * day, Date.parse(dates[0]))
    for (let t = start; t < end; t += day) {
      const date = new Date(t).toISOString().slice(0, 10)
      result.push({ date, tag_groups: 0, tag_counts: {}, ...older[date] })
    }
  }
  return result.concat(daily)
}

export function readings(days, tags, metric) {
  return tags.map((tag) => {
    const raw = days.map((d) =>
      d.tag_groups && d.tag_counts
        ? Object.hasOwn(d.tag_counts, tag)
          ? d.tag_counts[tag]
          : 0
        : null
    )
    let sum = 0
    const points = raw.map((n, i) => {
      sum += n ?? 0
      if (metric === 'total') return sum
      if (n == null) return null
      return metric === 'rate' ? (100 * n) / days[i].tag_groups : n
    })
    return { tag, raw, points }
  })
}

export function spark(days, tag) {
  const points = days.slice(-30).map((d) => d.tag_counts?.[tag] ?? 0)
  if (!points.length) return ''
  if (points.length === 1) points.push(points[0])
  const max = Math.max(...points, 1),
    gap = 140 / (points.length - 1)
  const path = points
    .map((v, i) => {
      const x = gap * i,
        y = 30 - (27 * v) / max
      return i
        ? 'C' +
            (x - 0.6 * gap) +
            ' ' +
            (30 - (27 * points[i - 1]) / max) +
            ' ' +
            (x - 0.4 * gap) +
            ' ' +
            y +
            ' ' +
            x +
            ' ' +
            y
        : 'M0 ' + y
    })
    .join('')

  return path
}
