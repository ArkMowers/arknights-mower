import { ref } from 'vue'

export const MANUAL_CANDIDATE_LIMIT = 24
export const manualDraftsKey = Symbol('recruitment-manual-drafts')

export const MANUAL_STATUSES = Object.freeze([
  'awaiting_choice',
  'queued',
  'applied',
  'stale',
  'cancelled',
  'failed'
])

export const MANUAL_STATUS_LABELS = Object.freeze({
  awaiting_choice: '待选择',
  queued: '等待执行',
  applied: '已开始招募',
  stale: '已失效',
  cancelled: '已取消',
  failed: '执行失败'
})

export function bestCombinationForTags(combinations, tags) {
  const list = Array.isArray(tags) ? tags.filter((tag) => typeof tag === 'string' && tag) : []
  const rows = Array.isArray(combinations) ? combinations : []
  const key = (values) => [...(values || [])].sort((a, b) => a.localeCompare(b, 'zh-CN')).join('|')
  const target = key(list)
  const exact = rows.find((combo) => key(combo?.tags) === target)
  if (exact) return { combo: exact, fallback: false }
  const usable = rows.filter(
    (combo) => (combo?.tags || []).length && combo.tags.every((tag) => list.includes(tag))
  )
  usable.sort(
    (left, right) =>
      (right.stars ?? 0) - (left.stars ?? 0) || (left.tags || []).length - (right.tags || []).length
  )
  return usable.length ? { combo: usable[0], fallback: true } : null
}

export function toggleTagSelection(current, tag, limit = 3) {
  const list = Array.isArray(current)
    ? current.filter((item) => typeof item === 'string' && item)
    : []
  if (typeof tag !== 'string' || !tag) return list.slice(0, limit)
  if (list.includes(tag)) return list.filter((item) => item !== tag)
  if (list.length >= limit) return list
  return [...list, tag]
}

export function emptyManual() {
  return { generated_at: null, items: [] }
}

function finiteInteger(value, minimum, maximum) {
  return Number.isInteger(value) && value >= minimum && value <= maximum
}

function normalizeCandidate(value) {
  if (!value || typeof value !== 'object') return null
  const charId = typeof value.char_id === 'string' && value.char_id ? value.char_id : null
  const name = typeof value.name === 'string' && value.name ? value.name : null
  if (!charId || !name) return null
  return {
    char_id: charId,
    name,
    stars: finiteInteger(value.stars, 1, 6) ? value.stars : null
  }
}

function normalizeCombination(value) {
  if (!value || !Array.isArray(value.tags)) return null
  const tags = value.tags.filter((tag) => typeof tag === 'string' && tag).slice(0, 3)
  if (!tags.length || !finiteInteger(value.stars, 1, 6)) return null
  return {
    tags,
    stars: value.stars,
    candidates: (Array.isArray(value.candidates) ? value.candidates : [])
      .map(normalizeCandidate)
      .filter(Boolean)
      .slice(0, MANUAL_CANDIDATE_LIMIT)
  }
}

function normalizeItem(value) {
  if (!value || typeof value !== 'object') return null
  if (!finiteInteger(value.id, 1, Number.MAX_SAFE_INTEGER)) return null
  if (!finiteInteger(value.slot, 1, 4)) return null
  const tags = (Array.isArray(value.tags) ? value.tags : [])
    .filter((tag) => typeof tag === 'string' && tag)
    .slice(0, 5)
  if (!tags.length) return null
  return {
    id: value.id,
    slot: value.slot,
    status: MANUAL_STATUSES.includes(value.status) ? value.status : 'stale',
    reason: typeof value.reason === 'string' ? value.reason : '',
    tag_group_id: typeof value.tag_group_id === 'string' ? value.tag_group_id : null,
    tags,
    observed_at: typeof value.observed_at === 'number' ? value.observed_at : null,
    expected_star: finiteInteger(value.expected_star, 1, 6) ? value.expected_star : null,
    selected_tags: Array.isArray(value.selected_tags)
      ? value.selected_tags.filter((tag) => typeof tag === 'string').slice(0, 3)
      : null,
    duration_minutes: finiteInteger(value.duration_minutes, 60, 540)
      ? value.duration_minutes
      : null,
    combinations: (Array.isArray(value.combinations) ? value.combinations : [])
      .map(normalizeCombination)
      .filter(Boolean)
      .slice(0, 25),
    recommended: normalizeCombination(value.recommended),
    status_detail: typeof value.status_detail === 'string' ? value.status_detail : null,
    created_at: typeof value.created_at === 'number' ? value.created_at : null,
    updated_at: typeof value.updated_at === 'number' ? value.updated_at : null
  }
}

export function normalizeManual(value) {
  if (!value || !Array.isArray(value.items)) throw new Error('公招手动处理格式无效')
  return {
    generated_at: typeof value.generated_at === 'number' ? value.generated_at : null,
    items: value.items.map(normalizeItem).filter(Boolean).slice(0, 20)
  }
}

export function createRecruitmentManual(axios) {
  const data = ref(emptyManual())
  const loading = ref(false)
  const loaded = ref(false)
  const error = ref('')
  const actionError = ref('')
  const saving = ref(false)
  const choosingId = ref(null)
  let sequence = 0
  let disposed = false

  async function load() {
    if (disposed || saving.value) return
    const request = ++sequence
    loading.value = true
    error.value = ''
    try {
      const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/recruitment/manual`, {
        timeout: 15000
      })
      if (disposed || request !== sequence) return
      data.value = normalizeManual(response.data)
      loaded.value = true
    } catch {
      if (!disposed && request === sequence) error.value = '读取待处理的公招位失败'
    } finally {
      if (!disposed && request === sequence) loading.value = false
    }
  }

  function replaceItem(item) {
    const items = data.value.items.filter((row) => row.id !== item.id)
    data.value = {
      ...data.value,
      items: [item, ...items].sort(
        (left, right) => (right.created_at ?? 0) - (left.created_at ?? 0)
      )
    }
  }

  async function mutate(id, request, failure) {
    if (disposed || saving.value) return null
    saving.value = true
    const operation = ++sequence
    loading.value = false
    choosingId.value = id
    actionError.value = ''
    try {
      const response = await request()
      if (disposed || operation !== sequence) return null
      const item = normalizeItem(response.data?.item)
      if (!item) throw new Error('公招手动处理格式无效')
      if (item.status === 'awaiting_choice' || item.status === 'queued') replaceItem(item)
      else
        data.value = { ...data.value, items: data.value.items.filter((row) => row.id !== item.id) }
      return { item, scheduled: response.data?.scheduled === true }
    } catch (cause) {
      if (!disposed && operation === sequence) {
        const status = cause?.response?.status
        actionError.value =
          status === 409
            ? '该请求正在执行或已结束，请重新读取公招数据。'
            : status === 404
              ? '这组标签已失效，请重新读取公招数据。'
              : status === 400
                ? '无法提交这组标签，请重新选择。'
                : failure
      }
      return null
    } finally {
      if (operation === sequence) {
        saving.value = false
        choosingId.value = null
      }
    }
  }

  function choose(id, tags, minutes) {
    return mutate(
      id,
      () =>
        axios.post(
          `${import.meta.env.VITE_HTTP_URL}/recruitment/manual`,
          minutes == null ? { id, tags } : { id, tags, minutes },
          { timeout: 15000 }
        ),
      '未能提交这组标签，请重试。'
    )
  }

  function cancel(id) {
    return mutate(
      id,
      () =>
        axios.delete(`${import.meta.env.VITE_HTTP_URL}/recruitment/manual/${id}`, {
          timeout: 15000
        }),
      '取消失败，请重试。'
    )
  }

  function reset() {
    sequence++
    data.value = emptyManual()
    loading.value = false
    loaded.value = false
    saving.value = false
    choosingId.value = null
    error.value = ''
    actionError.value = ''
  }

  function dispose() {
    disposed = true
    sequence++
  }

  return {
    data,
    loading,
    loaded,
    error,
    actionError,
    saving,
    choosingId,
    load,
    choose,
    cancel,
    reset,
    dispose
  }
}
