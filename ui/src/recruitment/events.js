import { ref } from 'vue'
import { RARE_TAGS } from './tags'

/**
 * 公招记录分页读取。after_id 读取较新的记录，before_id 读取紧邻的较早记录。
 * 接口返回的每页按 id 升序排列，页面合并后按倒序显示。
 */

export const EVENT_PAGE_SIZE = 50

export function emptyEvents() {
  return { events: [], next_cursor: 0, has_more: false }
}

function eventId(value) {
  return Number.isInteger(value) && value > 0 ? value : null
}

/** 校验并裁剪一页事件；不合法响应整体抛错，避免静默写入脏数据。 */
export function normalizeEventsPage(value) {
  if (!value || !Array.isArray(value.events)) throw new Error('公招事件格式无效')
  const events = value.events.filter(
    (row) => row && typeof row === 'object' && eventId(row.id) !== null
  )
  const lastId = events.length ? events.at(-1).id : 0
  return {
    events,
    next_cursor: Number.isInteger(value.next_cursor) ? value.next_cursor : lastId,
    has_more: value.has_more === true
  }
}

/** 合并已读事件与新区间，按 id 倒序去重：同一事件多次出现只保留一条。 */
export function mergeEvents(current, incoming) {
  const byId = new Map()
  for (const row of current || []) {
    if (row && eventId(row.id) !== null) byId.set(row.id, row)
  }
  for (const row of incoming || []) {
    if (row && eventId(row.id) !== null) byId.set(row.id, row)
  }
  return [...byId.values()].sort((left, right) => right.id - left.id)
}

export function createRecruitmentEvents(axios, { limit = EVENT_PAGE_SIZE } = {}) {
  const data = ref([])
  const loading = ref(false)
  const loaded = ref(false)
  const nextCursor = ref(null)
  const error = ref('')
  // olderExhausted：更早的历史已经取完，记录页据此隐藏「加载更早记录」。
  const olderExhausted = ref(false)
  let sequence = 0
  let disposed = false

  async function fetchPage(params) {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/recruitment/events`, {
      params: { ...params, limit },
      timeout: 15000
    })
    return normalizeEventsPage(response.data)
  }

  /** 通用正向翻页：after_id 之后的一页，追加并去重。 */
  async function load(afterId = 0, filters = {}) {
    if (disposed) return false
    const request = ++sequence
    loading.value = true
    error.value = ''
    try {
      const page = await fetchPage({
        ...filters,
        after_id: Number.isInteger(afterId) && afterId > 0 ? afterId : 0
      })
      if (disposed || request !== sequence) return false
      data.value = mergeEvents(data.value, page.events)
      nextCursor.value = page.has_more && page.next_cursor > afterId ? page.next_cursor : null
      loaded.value = true
      olderExhausted.value = !page.has_more && page.events.length === 0
      return true
    } catch {
      if (!disposed && request === sequence) error.value = '读取招募记录失败'
      return false
    } finally {
      if (!disposed && request === sequence) loading.value = false
    }
  }

  /** 使用最早一条已读记录的 id，读取紧邻的上一页，允许 id 之间存在空缺。 */
  async function loadOlder(beforeId, filters = {}) {
    if (disposed) return false
    const boundary = eventId(beforeId)
    if (boundary === null) return false
    const request = ++sequence
    loading.value = true
    error.value = ''
    try {
      const page = await fetchPage({ ...filters, before_id: boundary })
      if (disposed || request !== sequence) return false
      if (page.events.some((row) => row.id >= boundary)) {
        throw new Error('公招记录分页响应无效')
      }
      if (!page.events.length) {
        olderExhausted.value = true
        return false
      }
      data.value = mergeEvents(data.value, page.events)
      loaded.value = true
      olderExhausted.value = !page.has_more
      return true
    } catch {
      if (!disposed && request === sequence) error.value = '读取招募记录失败'
      return false
    } finally {
      if (!disposed && request === sequence) loading.value = false
    }
  }

  function reset() {
    sequence += 1
    data.value = []
    loading.value = false
    loaded.value = false
    error.value = ''
    olderExhausted.value = false
    nextCursor.value = null
  }

  function dispose() {
    disposed = true
    sequence += 1
  }

  return {
    data,
    loading,
    loaded,
    error,
    olderExhausted,
    nextCursor,
    limit,
    load,
    loadOlder,
    reset,
    dispose
  }
}

const RARE_TAG_SET = new Set(RARE_TAGS)
const MANUAL_DECISION_REASONS = new Set(['manual_rare_tag', 'manual_five_star'])
const RAW_OBSERVATION_KINDS = new Set([
  'slot_observed',
  'recognition_failed',
  'collection_requested'
])

/** payload.tags 既可能是字符串数组，也可能是 {tag} 数组，统一取名称。 */
export function payloadTagNames(tags) {
  return (Array.isArray(tags) ? tags : [])
    .map((tag) => (typeof tag === 'string' ? tag : tag?.tag))
    .filter((tag) => typeof tag === 'string' && tag)
}

export function isManualDecision(reason) {
  return MANUAL_DECISION_REASONS.has(reason)
}

/**
 * 记录页默认的重点事件包括招募结果、稀有标签、招募请求、招募确认和刷新确认。
 * slot_observed / recognition_failed / calculated 等详细记录默认收起。
 */
export function isImportantEvent(row) {
  const kind = row?.kind
  if (kind === 'result_observed' || kind === 'result_reobserved') return true
  if (kind === 'start_requested' || kind === 'start_confirmed' || kind === 'start_observed') {
    return true
  }
  if (kind === 'refresh_confirmed' || kind === 'rush_confirmed') return true
  if (kind === 'tags_observed') {
    return payloadTagNames(row.payload?.tags).some((tag) => RARE_TAG_SET.has(tag))
  }
  if (kind === 'decision') return isManualDecision(row.payload?.reason)
  return false
}

/** 巡检筛选显示公招位状态、识别失败和自动计算记录。 */
export function isRawObservation(row) {
  const kind = row?.kind
  if (RAW_OBSERVATION_KINDS.has(kind)) return true
  return kind === 'decision' && !isManualDecision(row.payload?.reason)
}

// 按标签组编号合并跨巡检的重复识别。刷新后即使文字相同也会拿到新的编号。
// 时间线按倒序传入，保留最近一次识别的位置。全部记录可逐条回看。
export function collapseRepeatedEvents(rows, { groupTags = true } = {}) {
  const groups = new Map()
  const collapsed = []
  for (const row of rows) {
    const previous = collapsed.at(-1)
    if (
      row.kind === 'slot_observed' &&
      previous?.row.kind === row.kind &&
      previous.row.run_id === row.run_id &&
      previous.row.payload?.state === row.payload?.state &&
      previous.row.slot === row.slot
    ) {
      previous.repeat++
      continue
    }
    const entry = { row, repeat: 1 }
    if (groupTags && row.kind === 'tags_observed' && row.tag_group_id) {
      const key = JSON.stringify([
        row.slot,
        row.tag_group_id,
        payloadTagNames(row.payload?.tags).toSorted()
      ])
      const group = groups.get(key)
      if (group) {
        group.repeat++
        continue
      }
      groups.set(key, entry)
    }
    collapsed.push(entry)
  }
  return collapsed
}
