import { ref } from 'vue'
import { payloadTagNames } from './events'
import { emptyBaseStaffing, normalizeBaseStaffing } from './baseStaffing'

export const slotStates = {
  unknown: { label: '暂无记录', tone: 'muted' },
  available: { label: '空闲', tone: 'available' },
  recruiting: { label: '招募中', tone: 'recruiting' },
  completed: { label: '招募完成', tone: 'completed' },
  locked: { label: '未解锁', tone: 'muted' }
}

export function emptyOverview() {
  return {
    generated_at: null,
    slots: [1, 2, 3, 4].map((slot) => ({
      slot,
      state: 'unknown',
      observed_at: null,
      tags: null,
      tag_group_id: null,
      tag_observed_at: null,
      selected_tags: null,
      duration_minutes: null,
      started_at: null,
      expected_finish_at: null,
      observed_finish_at: null,
      countdown_observed_at: null,
      last_result: null,
      link_status: null
    })),
    recent_events: [],
    base: emptyBaseStaffing()
  }
}

function timestamp(value) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

export function normalizeOverview(value) {
  if (!value || !Array.isArray(value.slots) || !Array.isArray(value.recent_events)) {
    throw new Error('公招记录格式无效')
  }
  const result = emptyOverview()
  result.generated_at = timestamp(value.generated_at)
  result.slots = result.slots.map((empty) => {
    const current = value.slots.find((row) => row?.slot === empty.slot)
    if (!current) return empty
    return {
      ...empty,
      ...current,
      state: Object.hasOwn(slotStates, current.state) ? current.state : 'unknown',
      observed_at: timestamp(current.observed_at),
      tag_observed_at: timestamp(current.tag_observed_at),
      started_at: timestamp(current.started_at),
      expected_finish_at: timestamp(current.expected_finish_at),
      observed_finish_at: timestamp(current.observed_finish_at),
      countdown_observed_at: timestamp(current.countdown_observed_at),
      tags: Array.isArray(current.tags)
        ? current.tags.slice(0, 5).filter((tag) => typeof tag?.tag === 'string')
        : null,
      selected_tags: Array.isArray(current.selected_tags)
        ? current.selected_tags.slice(0, 3).filter((tag) => typeof tag === 'string')
        : null
    }
  })
  result.recent_events = value.recent_events.slice(0, 50)
  result.base = normalizeBaseStaffing(value.base)
  return result
}

export function createRecruitmentOverview(axios) {
  const data = ref(emptyOverview())
  const loading = ref(false)
  const error = ref('')
  const loaded = ref(false)
  let version = 0
  let disposed = false

  async function load() {
    if (disposed) return
    const request = ++version
    loading.value = true
    error.value = ''
    try {
      const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/recruitment/overview`, {
        timeout: 15000
      })
      if (disposed || request !== version) return
      data.value = normalizeOverview(response.data)
      loaded.value = true
    } catch {
      if (!disposed && request === version) error.value = '读取公招位和招募记录失败'
    } finally {
      if (!disposed && request === version) loading.value = false
    }
  }

  function dispose() {
    disposed = true
    version++
  }

  return { data, loading, error, loaded, load, dispose }
}

export function formatTime(value) {
  const at = timestamp(value)
  return at === null
    ? '—'
    : new Date(at * 1000).toLocaleString('zh-CN', {
        timeZone: 'Asia/Shanghai',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false
      })
}

export function formatDuration(minutes) {
  if (!Number.isInteger(minutes) || minutes <= 0) return '时长未记录'
  const hours = Math.floor(minutes / 60)
  const remainder = minutes % 60
  return `${hours ? `${hours}小时` : ''}${remainder ? `${remainder}分` : ''}`
}

function recordStars(value) {
  return Number.isInteger(value) && value >= 1 && value <= 6 ? value : null
}

export function describeRecord(row) {
  const payload = row.payload || {}
  switch (row.kind) {
    case 'tags_observed': {
      const tags = payloadTagNames(payload.tags)
      return {
        title: payload.source === 'after_refresh' ? '刷新后的标签' : '识别到的标签',
        tags,
        detail: tags.length ? '' : '未能识别全部标签'
      }
    }
    case 'result_observed':
    case 'result_reobserved': {
      const stars = recordStars(payload.stars)
      return {
        title: `${row.kind === 'result_reobserved' ? '再次识别到' : '获得'}「${payload.name || '未知干员'}」`,
        stars,
        detail: [
          !stars && '星级未记录',
          row.kind === 'result_reobserved' && '重复识别，不计入获得次数'
        ]
          .filter(Boolean)
          .join('，')
      }
    }
    case 'refresh_requested':
      return { title: '已请求刷新标签', detail: '' }
    case 'refresh_confirmed':
      return { title: '标签已刷新', detail: '' }
    case 'start_requested': {
      const tags = payloadTagNames(payload.selected_tags)
      return {
        title: '已提交招募请求',
        tags,
        detail: formatDuration(payload.duration_minutes) + (tags.length ? '' : '，未选标签')
      }
    }
    case 'start_confirmed':
      return { title: '已开始招募', detail: '' }
    case 'start_observed':
      return { title: '招募中', detail: '' }
    case 'rush_confirmed':
      return { title: '使用加急许可', detail: '' }
    case 'collection_requested':
      return { title: '已请求收取干员', detail: '' }
    case 'slot_observed':
      return {
        title: `公招位${slotStates[payload.state]?.label || '状态未确认'}`,
        detail: ''
      }
    case 'recognition_failed':
      return {
        title: '识别失败',
        detail: payload.stage === 'result' ? '未能识别干员姓名' : '未能识别完整的公招信息'
      }
    case 'decision': {
      const labels = {
        manual_rare_tag:
          payload.expected_star === 6 ? '已保留「高级资深干员」标签' : '已保留「支援机械」标签',
        manual_five_star: '已保留五星组合',
        no_permit: '招聘许可不足',
        permit_reserved: '招聘许可数量低于三星招募阈值',
        calculated: '已计算标签组合'
      }
      const title = labels[payload.reason] || '公招记录'
      if (payload.reason === 'calculated') {
        const stars = recordStars(payload.expected_star)
        return { title, stars, detail: stars ? '保底' : '保底星级未知' }
      }
      return { title, detail: payload.reason?.startsWith('manual_') ? '等待手动选择标签' : '' }
    }
    default:
      return { title: '公招记录', detail: '' }
  }
}
