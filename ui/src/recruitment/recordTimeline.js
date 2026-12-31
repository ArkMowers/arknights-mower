import { combinationsOf, matchingPool, RECRUIT_BY_ID } from './calculator'
import { collapseRepeatedEvents, isImportantEvent, payloadTagNames } from './events'
import { clockTime, dateText, durationText, eventCategory } from './format'
import { describeRecord } from './overview'

const starNames = { 4: '四', 5: '五', 6: '六' }
const icons = {
  start_requested: 'start',
  start_confirmed: 'start',
  refresh_requested: 'refresh',
  refresh_confirmed: 'refresh',
  rush_confirmed: 'rush'
}
const headings = {
  tags_observed: '识别标签',
  refresh_confirmed: '刷新标签',
  start_confirmed: '开始招募'
}

function eventHeading(row, fallback) {
  if (row.kind === 'slot_observed' && row.payload?.state === 'recruiting') {
    const seconds = row.payload.remaining_seconds
    if (Number.isFinite(seconds) && seconds > 0)
      return '招募中，还剩 ' + durationText(Math.ceil(seconds / 60))
    return '招募中'
  }
  return headings[row.kind] || fallback
}

// 优先使用本轮计算时保存的组合。旧记录和只识别标签的操作可能没有计算结果。
export function tagDiscovery(names, recorded) {
  const hits = []
  const combos = recorded?.length
    ? recorded
    : combinationsOf([...new Set(names)].slice(0, 5)).map((tags) => ({ tags }))
  for (const combo of combos) {
    const tags = payloadTagNames(combo?.tags)
    if (!tags.length || !tags.every((t) => names.includes(t))) continue
    const saved =
      Array.isArray(combo.char_ids) && combo.char_ids.map((id) => RECRUIT_BY_ID.get(id)?.stars)
    const stars =
      saved?.length && saved.every(Boolean)
        ? saved
        : matchingPool(tags)
            .filter((op) => op.stars >= 3)
            .map((op) => op.stars)
    const grade = combo.stars ?? Math.min(...stars)
    if (!starNames[grade]) continue
    hits.push({ tags, grade, ceiling: Math.max(grade, ...stars) })
  }
  if (!hits.length) return null
  const minimal = hits.filter(
    (a) =>
      !hits.some(
        (b) =>
          b.grade >= a.grade &&
          b.tags.length < a.tags.length &&
          b.tags.every((t) => a.tags.includes(t))
      )
  )
  minimal.sort((a, b) => b.grade - a.grade || a.tags.length - b.tags.length)
  const { grade, tags } = minimal[0]
  const single = tags.length === 1
  const examples = minimal
    .filter((m) => m.grade === grade && (m.tags.length === 1) === single)
    .slice(0, 2)
  const above = examples.some((m) => m.ceiling > grade)
  return {
    grade,
    title:
      '发现' + starNames[grade] + '星' + (above ? '及以上' : '') + (single ? '标签' : '标签组合'),
    examples: examples.map((m) => ({
      tags: m.tags,
      tip:
        m.tags.join('、') +
        '，标签保留时' +
        (m.ceiling > grade ? '最低' : '') +
        starNames[grade] +
        '星'
    })),
    solo: new Map(minimal.filter((m) => m.tags.length === 1).map((m) => [m.tags[0], m.grade]))
  }
}

function inScope(row, focus) {
  const { slot, start, end } = focus.filters || {}
  if (
    (slot && slot !== row.slot) ||
    (start != null && row.occurred_at < start) ||
    (end != null && row.occurred_at >= end)
  )
    return false
  if (focus.kind === 'tags')
    return row.kind === 'tags_observed' && payloadTagNames(row.payload?.tags).includes(focus.name)
  return row.kind === 'result_observed' && row.payload?.name === focus.name
}

function sameSlot(a, b) {
  return a?.run_id && a.run_id === b.run_id && a.slot === b.slot
}

// 跨轮次的识别只说明当时的状态，不能据此补出本轮执行的动作。
function links(rows) {
  const byId = new Map(rows.filter((r) => r.event_id).map((r) => [r.event_id, r]))
  const starts = new Map(),
    refreshes = new Map(),
    observations = new Map(),
    scores = new Map()
  const merged = new Set(),
    refreshed = new Set(),
    firstAt = new Map()
  for (const row of rows) {
    const data = row.payload
    const key = groupKey(row)
    if (row.run_id && Number.isFinite(row.occurred_at)) firstAt.set(row.run_id, row.occurred_at)
    if (row.kind === 'tags_observed') {
      if (key) observations.set(key, row)
      const refresh = byId.get(data?.refresh_event_id)
      if (
        refresh?.kind === 'refresh_confirmed' &&
        sameSlot(refresh, row) &&
        refresh.link_status === 'same_run' &&
        data.source === 'after_refresh'
      ) {
        refreshes.set(refresh.id, row)
        refreshed.add(row.id)
        merged.add(row.id)
      }
    }
    if (row.kind === 'refresh_confirmed' && row.link_status === 'same_run') {
      const request = byId.get(data?.request_event_id)
      if (request?.kind === 'refresh_requested' && sameSlot(request, row)) merged.add(request.id)
    }
    if (row.kind === 'start_confirmed') {
      const request = byId.get(data?.request_event_id)
      if (
        request?.kind === 'start_requested' &&
        sameSlot(request, row) &&
        row.link_status === 'same_run' &&
        row.recruitment_id &&
        request.recruitment_id === row.recruitment_id &&
        request.tag_group_id === row.tag_group_id
      ) {
        starts.set(row.id, request)
        merged.add(request.id)
      }
    }
    if (
      key &&
      row.kind === 'decision' &&
      data?.reason === 'calculated' &&
      Array.isArray(data.combinations)
    )
      scores.set(key, data.combinations)
  }
  const used = new Set()
  for (const row of rows) {
    const key = groupKey(row)
    if (!observations.has(key)) continue
    if (row.kind === 'start_requested') used.add(observations.get(key).id)
    if (row.kind === 'decision' && isImportantEvent(row)) {
      used.add(observations.get(key).id)
      merged.add(row.id)
    }
  }
  return { starts, refreshes, merged, refreshed, used, scores, firstAt }
}

function groupKey(row) {
  return row.run_id && row.tag_group_id
    ? JSON.stringify([row.run_id, row.slot, row.tag_group_id])
    : null
}

export function recordItems(events, filter, focus) {
  const rows = events.toSorted((a, b) => (b.occurred_at ?? 0) - (a.occurred_at ?? 0) || b.id - a.id)
  const { starts, refreshes, merged, refreshed, used, scores, firstAt } = links(rows)
  const discoveries = new Map()
  const important = !focus && filter === 'important'
  const includeTags = focus ? focus.kind === 'tags' : !['starts', 'results'].includes(filter)
  const visible = rows.filter((row) => {
    if (focus && !inScope(row, focus)) return false
    if (includeTags && row.kind === 'tags_observed') {
      const names = payloadTagNames(row.payload?.tags)
      discoveries.set(row.id, tagDiscovery(names, scores.get(groupKey(row))))
    }
    if (focus || filter === 'all') return true
    if (important) {
      if (merged.has(row.id)) return false
      return (
        isImportantEvent(row) ||
        !!discoveries.get(row.id) ||
        used.has(row.id) ||
        (row.kind === 'decision' && ['no_permit', 'permit_reserved'].includes(row.payload?.reason))
      )
    }
    if (filter !== 'tags' && merged.has(row.id)) return false
    return eventCategory(row.kind) === filter
  })
  return collapseRepeatedEvents(visible, { groupTags: !!focus || filter === 'tags' }).map(
    ({ row, repeat }) => {
      const description = describeRecord(row)
      const start = starts.get(row.id)
      const refresh = filter !== 'all' && refreshes.get(row.id)
      const afterRefresh = (filter === 'tags' || focus) && refreshed.has(row.id)
      const info = start && filter !== 'all' ? describeRecord(start) : description
      const isResult = eventCategory(row.kind) === 'results'
      const opName = isResult && typeof row.payload?.name === 'string' ? row.payload.name : ''
      const tags = refresh ? payloadTagNames(refresh.payload?.tags) : info.tags || []
      const discovery = discoveries.get(refresh?.id ?? row.id)
      const icon = afterRefresh ? 'refresh' : icons[row.kind]
      const title = afterRefresh ? '刷新标签' : eventHeading(row, description.title)
      const detail = info.detail
      const stamp = clockTime(row.occurred_at, true)
      const visit = row.run_id
        ? 'run:' + row.run_id
        : stamp
          ? 'minute:' + Math.floor(row.occurred_at / 60)
          : 'entry:' + row.id
      return {
        row,
        repeat,
        opName,
        stars: info.stars,
        icon,
        title,
        tags,
        detail,
        discovery,
        visit,
        visitStart: firstAt.get(row.run_id) ?? row.occurred_at,
        time: stamp || '—',
        showTitle:
          !discovery ||
          row.kind !== 'tags_observed' ||
          filter === 'all' ||
          filter === 'tags' ||
          !!focus,
        unmatchedResult:
          row.kind === 'result_observed' && row.link_status === 'recovered_unverified'
      }
    }
  )
}

// 本地分页的边界延伸到这一轮的末尾。上一页接口返回同一轮的更早记录时，再合并到原分支。
export function recordVisits(items, limit, filter) {
  const visits = new Map()
  for (const [i, entry] of items.entries()) {
    const key = entry.visit
    if (i >= limit && !visits.has(key)) continue
    if (!visits.has(key)) visits.set(key, { key, entries: [] })
    visits.get(key).entries.push(entry)
  }
  return [...visits.values()]
    .map((visit) => {
      const entries = visit.entries.reverse()
      const branches = new Map()
      for (const e of entries) {
        const slot = e.row.slot
        if (!branches.has(slot)) branches.set(slot, [])
        branches.get(slot).push(e)
      }
      const start = entries[0].visitStart
      const date = dateText(start)
      const short = date?.slice(5) || '—'
      const day = date ? short.replace('/', ' 月 ') + ' 日' : '时间未知'
      const time = clockTime(start) || '—'
      const slots = [...branches.keys()]
      const faces = entries.filter((e) => e.opName && e.row.kind === 'result_observed')
      const labels = new Set()
      if (entries.some((e) => e.tags.includes('高级资深干员'))) labels.add('高级资深干员')
      for (const e of entries) {
        if (e.opName || e.row.kind === 'tags_observed') continue
        labels.add(e.title)
      }
      const summary = ['important', 'all'].includes(filter)
        ? [...labels].slice(0, 2).join('、') || (faces.length ? '获得干员' : '识别标签')
        : slots.join('、') + ' 号位'
      return {
        ...visit,
        branches,
        start,
        day,
        date,
        short,
        time,
        summary,
        faces,
        label: short + ' ' + time
      }
    })
    .sort((a, b) => (b.start ?? 0) - (a.start ?? 0))
}

export function recordPages(visits, single) {
  if (!single)
    return visits.map((v) => ({
      key: v.key,
      label: v.label,
      heading: v.day + '　' + v.time,
      groups: [...v.branches].map(([slot, entries]) => ({ key: slot, entries }))
    }))
  return [1, 2, 3, 4].map((slot) => {
    const groups = []
    let date
    for (const v of visits) {
      if (!v.branches.has(slot)) continue
      groups.push({
        key: v.key,
        time: v.time,
        day: date !== v.date ? v.day : null,
        entries: v.branches.get(slot)
      })
      date = v.date
    }
    return { key: slot, label: slot + ' 号位', groups }
  })
}
