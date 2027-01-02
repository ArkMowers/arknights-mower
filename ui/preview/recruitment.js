import fixture from './recruitment-statistics.json'
import { emptyBaseStaffing } from '../src/recruitment/baseStaffing'
import { emptyOverview } from '../src/recruitment/overview'
import { emptyStatistics } from '../src/recruitment/statistics'

const timeFields = new Set([
  'generated_at',
  'occurred_at',
  'observed_at',
  'tag_observed_at',
  'started_at',
  'expected_finish_at',
  'next_refresh_at',
  'first_observed_at',
  'last_observed_at',
  'last_seen_at',
  'start',
  'end',
  'bound_at',
  'created_at',
  'updated_at',
  'applied_at'
])

// 与后端一致的事件类型，预览接口按同一集合校验 kind。
const EVENT_KINDS = new Set([
  'slot_observed',
  'tags_observed',
  'refresh_requested',
  'refresh_confirmed',
  'start_requested',
  'start_confirmed',
  'start_observed',
  'rush_confirmed',
  'collection_requested',
  'result_observed',
  'result_reobserved',
  'recognition_failed',
  'decision'
])

// 日汇总按北京时间平移。历史明细在日内以示例生成时刻为界分段映射，
// 确保各条记录仍落在原来的统计日和查询范围内。倒计时保留原始间隔。
const DAY = 86400
const localMidnight = (at) => Math.floor((at + 8 * 3600) / DAY) * DAY - 8 * 3600

function historyTime(at, now) {
  const anchor = fixture.generated_at - localMidnight(fixture.generated_at)
  const current = now - localMidnight(now)
  const elapsed = at - localMidnight(at)
  const shifted =
    elapsed <= anchor
      ? (elapsed / anchor) * current
      : current + ((elapsed - anchor) / (DAY - anchor)) * (DAY - current)
  return localMidnight(at) + localMidnight(now) - localMidnight(fixture.generated_at) + shifted
}

function example(value, now) {
  const delta = now - fixture.generated_at
  const dayShift = (localMidnight(now) - localMidnight(fixture.generated_at)) / DAY
  function copy(current, key) {
    if ((key === 'occurred_at' || key === 'last_seen_at') && Number.isFinite(current))
      return historyTime(current, now)
    if (timeFields.has(key) && typeof current === 'number') return current + delta
    if (key === 'date' && typeof current === 'string') {
      return new Date(Date.parse(`${current}T00:00:00Z`) + dayShift * 86400000)
        .toISOString()
        .slice(0, 10)
    }
    if (Array.isArray(current)) return current.map((item) => copy(item))
    if (current && typeof current === 'object') {
      return Object.fromEntries(
        Object.entries(current).map(([name, item]) => [name, copy(item, name)])
      )
    }
    return current
  }
  return copy(value)
}

/**
 * 解析离线预览的查询开关：
 * manual=0 关闭待处理，manual=queued 额外演示等待执行状态，empty=1 使用空示例。
 */
function queryValue(search, name) {
  const text = typeof search === 'string' ? search.replace(/^\?/, '') : ''
  for (const pair of text.split('&')) {
    if (!pair) continue
    const [rawKey, rawValue = ''] = pair.split('=')
    try {
      if (decodeURIComponent(rawKey) === name) return decodeURIComponent(rawValue)
    } catch {
      continue
    }
  }
  return null
}

export function previewRecruitmentOptions(search = '') {
  const manual = queryValue(search, 'manual')
  return {
    manual: manual !== '0',
    manualQueued: manual === 'queued',
    empty: queryValue(search, 'empty') === '1'
  }
}

export function createRecruitmentBasePreview(now = Date.now() / 1000, options = {}) {
  if (options.empty) {
    return { ...emptyBaseStaffing(), generated_at: now }
  }
  const observedAt = now - 180
  return {
    generated_at: now,
    source: 'live',
    observed_at: observedAt,
    progression_available: true,
    office_level: 3,
    dorm_levels: [5, 5, 5, 5],
    office_plan: {
      primaries: ['艾雅法拉'],
      replacements: ['梓兰']
    },
    rooms: [
      {
        room: 'contact',
        room_type: 'office',
        label: '人力办公室',
        level: 3,
        operators: [
          {
            name: '梓兰',
            mood: 20.8,
            recorded_mood: 21.4,
            mood_observed_at: observedAt,
            mood_source: 'live',
            depletion_rate: 0.55,
            upper_limit: 24,
            lower_limit: 0,
            workaholic: false,
            owned: true,
            phase: 1,
            level: 55
          }
        ]
      },
      {
        room: 'central',
        room_type: 'control',
        label: '控制中枢',
        level: 5,
        operators: [
          {
            name: '八幡海铃',
            mood: 22.4,
            recorded_mood: 22.8,
            mood_observed_at: observedAt,
            mood_source: 'live',
            depletion_rate: 0.7,
            upper_limit: 24,
            lower_limit: 0,
            workaholic: false,
            owned: true,
            phase: 2,
            level: 60
          },
          {
            name: '玛恩纳',
            mood: 19.2,
            recorded_mood: 19.6,
            mood_observed_at: observedAt,
            mood_source: 'live',
            depletion_rate: 0.5,
            upper_limit: 24,
            lower_limit: 0,
            workaholic: false,
            owned: true,
            phase: 2,
            level: 90
          },
          {
            name: '阿米娅',
            mood: 21.5,
            recorded_mood: 22.0,
            mood_observed_at: observedAt,
            mood_source: 'live',
            depletion_rate: 0.7,
            upper_limit: 24,
            lower_limit: 0,
            workaholic: false,
            owned: true,
            phase: 2,
            level: 80
          },
          {
            name: '凯尔希',
            mood: 21.0,
            recorded_mood: 21.5,
            mood_observed_at: observedAt,
            mood_source: 'live',
            depletion_rate: 0.7,
            upper_limit: 24,
            lower_limit: 0,
            workaholic: false,
            owned: true,
            phase: 2,
            level: 90
          }
        ]
      },
      {
        room: 'dormitory_1',
        room_type: 'dormitory',
        label: '1 号宿舍',
        level: 5,
        operators: [
          {
            name: '艾雅法拉',
            mood: 14.6,
            recorded_mood: 13.8,
            mood_observed_at: observedAt,
            mood_source: 'live',
            depletion_rate: null,
            upper_limit: 24,
            lower_limit: 0,
            workaholic: false,
            owned: true,
            phase: 2,
            level: 90
          }
        ]
      }
    ],
    expedited_permit: {
      name: '加急许可',
      item_id: '7002',
      count: 28,
      observed_at: observedAt,
      source: 'warehouse'
    },
    pool_roster: {
      char_123_fang: { owned: true, potential: 6 },
      char_240_wyvern: { owned: true, potential: 4 },
      char_284_spot: { owned: true, potential: 5 },
      char_196_sunbr: { owned: true, potential: 3 },
      char_148_nearl: { owned: false, potential: null },
      char_103_angel: { owned: true, potential: 6 },
      char_172_svrash: { owned: true, potential: 3 },
      char_311_mudrok: { owned: false, potential: null },
      char_416_zumama: { owned: false, potential: null },
      char_293_thorns: { owned: true, potential: 2 },
      char_350_surtr: { owned: true, potential: 4 },
      char_264_f12yin: { owned: false, potential: null },
      char_017_huang: { owned: true, potential: 5 },
      char_188_helage: { owned: false, potential: null },
      char_263_skadi: { owned: true, potential: 1 },
      char_144_red: { owned: true, potential: 6 },
      char_102_texas: { owned: true, potential: 6 },
      char_242_otter: { owned: true, potential: 4 },
      char_158_milu: { owned: false, potential: null },
      char_237_gravel: { owned: true, potential: 6 },
      char_376_therex: { owned: true, potential: 4 },
      char_4136_phonor: { owned: false, potential: null },
      char_4188_confes: { owned: false, potential: null },
      char_4227_gallus: { owned: false, potential: null }
    }
  }
}

export function createRecruitmentPreview(now = Date.now() / 1000, options = {}) {
  if (options.empty) {
    return {
      ...example(emptyOverview(), now),
      generated_at: now,
      base: createRecruitmentBasePreview(now, options)
    }
  }
  return {
    ...example(fixture.overview, now),
    base: createRecruitmentBasePreview(now, options)
  }
}

export function createRecruitmentAccountPreview(now = Date.now() / 1000) {
  return example(fixture.account || { binding: null, accounts: [] }, now)
}

export function createUnboundRecruitmentRewardsPreview(now = Date.now() / 1000) {
  return example(
    fixture.unbound_rewards || { account_bound: false, coverage: { unattributed_results: 0 } },
    now
  )
}

/**
 * 手动处理示例：默认只返回 awaiting_choice（与四席状态一致，避免等待执行与已结束的位冲突）；
 * ?manual=queued 时额外返回 queued 行，applied 只留在历史夹具里。
 */
export function createRecruitmentManualPreview(now = Date.now() / 1000, options = {}) {
  const source = fixture.manual?.items || []
  const items =
    options.manual === false || options.empty
      ? []
      : example(source, now).filter(
          (item) =>
            item.status === 'awaiting_choice' ||
            (item.status === 'queued' && options.manualQueued === true)
        )
  items.sort((left, right) => (right.created_at ?? 0) - (left.created_at ?? 0))
  return { generated_at: now, items }
}

function integerParameter(value, name, minimum, maximum, fallback) {
  if (value === undefined || value === null || value === '') return fallback
  const parsed = Number(value)
  if (!Number.isInteger(parsed) || parsed < minimum || parsed > maximum) {
    throw new Error(`${name} 参数无效`)
  }
  return parsed
}

function timestampParameter(value, name) {
  if (value === undefined || value === null || value === '') return null
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || parsed < 0) throw new Error(`${name} 必须为非负有限时间戳`)
  return parsed
}

// 总览只保留最近 50 条。按公招位取回示例中的其余聘用和稀有标签，保持每日人数与统计相符。
export function recruitmentEventArchive(now = Date.now() / 1000) {
  const recent = fixture.overview.recent_events.toSorted((left, right) => left.id - right.id)
  const known = new Set(recent.map((row) => row.event_id))
  const groups = new Set(
    recent.filter((row) => row.kind === 'tags_observed').map((row) => row.tag_group_id)
  )
  const older = []
  for (const slot of [1, 2, 3, 4]) {
    const stats = fixture.variants[`all:${slot}`]
    for (const { event_id, occurred_at, name, stars, char_id } of stats.rewards.details) {
      if (known.has(event_id)) continue
      known.add(event_id)
      older.push({
        slot,
        event_id,
        occurred_at,
        kind: 'result_observed',
        payload: { name, stars, char_id }
      })
    }
    for (const row of stats.rare) {
      for (const { tag_group_id, occurred_at, tags } of row.records) {
        if (!tag_group_id || groups.has(tag_group_id)) continue
        groups.add(tag_group_id)
        older.push({
          slot,
          tag_group_id,
          event_id: 'preview-tags-' + tag_group_id,
          occurred_at,
          kind: 'tags_observed',
          payload: { tags }
        })
      }
    }
  }
  older.sort((left, right) => left.occurred_at - right.occurred_at)
  const archive = older.map((row, index) => ({
    id: recent[0].id - older.length + index,
    run_id: 'preview-history-' + Math.floor(row.occurred_at / 60),
    tag_group_id: null,
    recruitment_id: null,
    link_status: 'unpaired',
    ...row
  }))
  return example([...archive, ...recent], now)
}

/** 预览用事件分页，字段与后端 query_events 保持一致。 */
export function createRecruitmentEventsPreview(params = {}, now = Date.now() / 1000, options = {}) {
  const usedAfter =
    params.after_id !== undefined && params.after_id !== null && params.after_id !== ''
  const usedBefore =
    params.before_id !== undefined && params.before_id !== null && params.before_id !== ''
  if (usedAfter && usedBefore) throw new Error('after_id 与 before_id 不能同时使用')
  const limit = integerParameter(params.limit, 'limit', 1, 200, 100)
  const beforeId = usedBefore
    ? integerParameter(params.before_id, 'before_id', 0, Number.MAX_SAFE_INTEGER, 0)
    : null
  const afterId = usedBefore
    ? 0
    : integerParameter(params.after_id, 'after_id', 0, Number.MAX_SAFE_INTEGER, 0)
  const slot = integerParameter(params.slot, 'slot', 1, 4, null)
  const kind =
    params.kind === undefined || params.kind === null || params.kind === ''
      ? null
      : String(params.kind)
  if (kind !== null && !EVENT_KINDS.has(kind)) throw new Error('公招记录类型无效')
  const start = timestampParameter(params.start, 'start')
  const end = timestampParameter(params.end, 'end')
  if (start !== null && end !== null && start >= end) throw new Error('start 必须早于 end')
  const archive = options.empty ? [] : recruitmentEventArchive(now)
  const matched = archive.filter((event) => {
    if (beforeId !== null && event.id >= beforeId) return false
    if (beforeId === null && event.id <= afterId) return false
    if (slot !== null && event.slot !== slot) return false
    if (kind !== null && event.kind !== kind) return false
    if (start !== null && event.occurred_at < start) return false
    if (end !== null && event.occurred_at >= end) return false
    return true
  })
  if (beforeId !== null) {
    // 反向翻页返回紧邻更早的一页，按升序（旧 → 新），与后端 before_id 一致。
    const events = matched.slice(-limit)
    return {
      events,
      next_cursor: events.length ? events[0].id : beforeId,
      has_more: matched.length > limit
    }
  }
  const events = matched.slice(0, limit)
  return {
    events,
    next_cursor: events.length ? events.at(-1).id : afterId,
    has_more: matched.length > limit
  }
}

function statisticsFilter(params, now) {
  const slot = params.slot == null ? null : Number(params.slot)
  if (slot !== null && ![1, 2, 3, 4].includes(slot)) throw new Error('示例公招位无效')
  let range = 'all'
  if (params.start != null) {
    const start = Number(params.start)
    const end = params.end == null ? now : Number(params.end)
    const days = Math.round((end - start) / 86400)
    if (!Number.isFinite(start) || !Number.isFinite(end) || ![7, 30, 90].includes(days)) {
      throw new Error('离线示例仅提供全部历史或近7、30、90天')
    }
    range = String(days)
  }
  return { range, slot }
}

// 示例文件只保留了稀有标签和最近几次识别。按号位和日期补齐示例中的三种普通组合，
// 让趋势、出现记录和翻页使用同一批数据。
function previewTagGroups(range, slot, now) {
  const since = range === 'all' ? 0 : fixture.generated_at - Number(range) * DAY
  const groups = new Map()
  for (const event of recruitmentEventArchive(fixture.generated_at)) {
    if (
      event.kind !== 'tags_observed' ||
      (slot && slot !== event.slot) ||
      groups.has(event.tag_group_id) ||
      event.occurred_at < since
    )
      continue
    const tags = event.payload.tags.map((t) => t.tag ?? t)
    if (tags.length !== 5) continue
    groups.set(event.tag_group_id, {
      slot: event.slot,
      occurred_at: event.occurred_at,
      tag_group_id: event.tag_group_id,
      tags,
      source: event.payload.source || 'unknown'
    })
  }
  const rows = [...groups.values()]
  for (const n of slot ? [slot] : [1, 2, 3, 4]) {
    const stats = fixture.variants[`${range}:${n}`]
    const known = rows.filter((g) => g.slot === n)
    const remaining = [
      ['输出', '生存', '费用回复'],
      ['治疗', '重装干员', '防护'],
      ['快速复活', '特种干员', '费用回复']
    ].map((tags) => ({
      tags,
      count:
        (stats.tags.find((r) => r.tag === tags[0])?.count ?? 0) -
        known.filter((g) => g.tags.includes(tags[0])).length
    }))
    for (const { date, tag_groups } of stats.daily.days) {
      const midnight = Date.parse(date + 'T00:00:00+08:00') / 1000
      const missing =
        tag_groups - known.filter((g) => localMidnight(g.occurred_at) === midnight).length
      const from = Math.max(midnight, since)
      const to = Math.min(midnight + DAY, fixture.generated_at)
      for (let i = 0; i < missing; i++) {
        const pattern = remaining.sort((a, b) => b.count - a.count)[0]
        pattern.count--
        rows.push({
          slot: n,
          tag_group_id: `example-${n}-${date}-${i}`,
          occurred_at: from + ((to - from) * (i + 1)) / (missing + 1),
          tags: ['近战位', '先锋干员', ...pattern.tags],
          source: 'unknown'
        })
      }
    }
  }
  return example(
    rows.sort((a, b) => b.occurred_at - a.occurred_at),
    now
  )
}

export function createRecruitmentTagGroupsPreview(params, options = {}) {
  if (options.empty) return { groups: [] }
  const now = Number(params.through) / 1000
  const { range, slot } = statisticsFilter(params, now)
  const offset = Number(params.offset ?? 0)
  const groups = previewTagGroups(range, slot, now).filter((row) => row.tags.includes(params.tag))
  return { groups: groups.slice(offset, offset + 20) }
}

export function createRecruitmentStatisticsPreview(
  params = {},
  now = Date.now() / 1000,
  options = {}
) {
  const { range, slot } = statisticsFilter(params, now)
  if (options.empty) {
    const value = emptyStatistics()
    value.generated_at = now
    value.filters = {
      start: params.start == null ? null : Number(params.start),
      end: params.end == null ? null : Number(params.end),
      slot
    }
    return value
  }
  const result = example(fixture.variants[`${range}:${slot || 'all'}`], now)
  const groups = previewTagGroups(range, slot, now)
  result.tag_history = { through: Math.round(now * 1000), truncated: false, earlier_days: {} }
  const days = new Map(
    result.daily.days.map((day) => {
      day.tag_counts = {}
      return [day.date, day]
    })
  )
  for (const group of groups) {
    const date = new Date((group.occurred_at + 28800) * 1000).toISOString().slice(0, 10)
    const day = days.get(date)
    if (day) for (const tag of group.tags) day.tag_counts[tag] = (day.tag_counts[tag] || 0) + 1
  }
  for (const row of result.tags) {
    row.records = groups.filter((group) => group.tags.includes(row.tag)).slice(0, 5)
  }
  result.filters = {
    start: params.start == null ? null : Number(params.start),
    end: params.end == null ? null : Number(params.end),
    slot
  }
  return result
}
