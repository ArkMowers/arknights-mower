import { ref } from 'vue'

const bucket = () => ({
  tag_groups: 0,
  complete_tag_groups: 0,
  confirmed_new_groups: 0,
  starts: 0,
  observed_starts: 0,
  results: 0,
  reobserved_results: 0,
  refreshes: 0,
  known_guarantee_groups: 0,
  four_plus_rate: null,
  five_plus_rate: null,
  period_days: null,
  daily_starts: null,
  stars: Array.from({ length: 6 }, (_, index) => ({ stars: index + 1, count: 0, rate: null })),
  top: 0,
  senior: 0,
  robot: 0,
  four_plus_groups: 0,
  five_plus_groups: 0
})

export function emptyStatistics() {
  return {
    generated_at: null,
    filters: { start: null, end: null, slot: null },
    coverage: {
      event_count: 0,
      tag_groups: 0,
      complete_tag_groups: 0,
      confirmed_new_groups: 0,
      first_seen_groups: 0,
      unknown_source_groups: 0,
      incomplete_tag_groups: 0,
      reobserved_tag_groups: 0,
      recognition_failures: 0,
      unverified_refreshes: 0,
      pair_rows_truncated: false,
      first_observed_at: null,
      last_observed_at: null
    },
    summary: bucket(),
    slots: [1, 2, 3, 4].map((slot) => ({ slot, ...bucket() })),
    tags: [],
    pairs: [],
    rare: [],
    operators: [],
    guarantees: {
      known_groups: 0,
      unknown_groups: 0,
      star_counts: {},
      four_plus_groups: 0,
      five_plus_groups: 0,
      multiple_combinations_groups: 0,
      robot_four_plus_groups: 0,
      top_senior_together_groups: 0,
      dependencies: [],
      dependencies_truncated: false
    },
    refresh: {
      confirmed: 0,
      paired: 0,
      unpaired: 0,
      improved: 0,
      equal: 0,
      decreased: 0,
      four_plus_after: 0,
      five_plus_after: 0,
      top_after: 0,
      senior_after: 0,
      refreshes_per_four_plus: null,
      after_tags_samples: 0,
      after_guarantee_samples: 0,
      improved_rate: null,
      four_plus_after_rate: null,
      five_plus_after_rate: null,
      top_after_rate: null,
      senior_after_rate: null
    },
    outcomes: {
      results: 0,
      paired: 0,
      unpaired: 0,
      reobserved: 0,
      above_guarantee: 0,
      no_guarantee_four: 0,
      no_guarantee_five: 0,
      suspected_drop_results: 0,
      drop_eligible_results: 0,
      drop_unknown_results: 0,
      non_guarantee_samples: 0,
      no_guarantee_four_rate: null,
      no_guarantee_five_rate: null,
      suspected_drop_rate: null,
      expected_known_results: 0,
      below_guarantee: 0,
      four_plus_to_three: 0
    },
    opportunities: {
      four_plus_groups: 0,
      started_groups: 0,
      manual_retained_groups: 0,
      result_groups: 0,
      unknown_groups: 0
    },
    daily: { timezone: 'Asia/Shanghai', days: [], truncated: false },
    inventory: { account_known: false, items: [] },
    office: {
      account_bound: false,
      latest: null,
      recovered_count: null,
      spent_count: null,
      estimated_full_seconds: null,
      estimated_missed_refreshes: null,
      coverage: {
        observations: 0,
        recovery_intervals: 0,
        estimated_intervals: 0,
        first_observed_at: null,
        last_observed_at: null
      }
    },
    current_potential: {
      source: 'skland',
      available: false,
      observed_at: null,
      account_known: false,
      robots: [],
      full_potential: 0,
      owned: 0
    },
    unavailable: []
  }
}

export function normalizeStatistics(value) {
  if (
    !value ||
    !value.summary ||
    !value.coverage ||
    !['slots', 'tags', 'pairs', 'rare', 'operators', 'unavailable'].every((key) =>
      Array.isArray(value[key])
    )
  ) {
    throw new Error('公招统计格式无效')
  }
  const empty = emptyStatistics()
  return {
    ...empty,
    ...value,
    coverage: { ...empty.coverage, ...value.coverage },
    summary: { ...empty.summary, ...value.summary },
    guarantees: { ...empty.guarantees, ...value.guarantees },
    refresh: { ...empty.refresh, ...value.refresh },
    outcomes: { ...empty.outcomes, ...value.outcomes },
    opportunities: { ...empty.opportunities, ...value.opportunities },
    office: {
      ...empty.office,
      ...value.office,
      coverage: { ...empty.office.coverage, ...value.office?.coverage }
    },
    inventory: {
      ...empty.inventory,
      ...value.inventory,
      items: Array.isArray(value.inventory?.items) ? value.inventory.items : []
    },
    current_potential: {
      ...empty.current_potential,
      ...value.current_potential,
      robots: Array.isArray(value.current_potential?.robots) ? value.current_potential.robots : []
    },
    daily: {
      ...empty.daily,
      ...value.daily,
      days: Array.isArray(value.daily?.days) ? value.daily.days.slice(-90) : []
    }
  }
}

export function statisticsParameters(range = 'all', slot = 'all', now = Date.now() / 1000) {
  const params = {}
  if (range !== 'all') {
    const days = Number(range)
    if (![7, 30, 90].includes(days)) throw new Error('统计日期范围无效')
    params.start = now - days * 86400
    params.end = now
  }
  if (slot !== 'all') {
    if (![1, 2, 3, 4].includes(slot)) throw new Error('统计公招位无效')
    params.slot = slot
  }
  return params
}

export function createRecruitmentStatistics(axios) {
  const data = ref(emptyStatistics())
  const loading = ref(false)
  const loaded = ref(false)
  const error = ref('')
  let sequence = 0
  let disposed = false
  async function load(params = {}) {
    if (disposed) return
    const request = ++sequence
    loading.value = true
    error.value = ''
    try {
      const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/recruitment/statistics`, {
        params,
        timeout: 15000
      })
      if (disposed || request !== sequence) return
      data.value = normalizeStatistics(response.data)
      loaded.value = true
    } catch {
      if (!disposed && request === sequence) error.value = '读取公招统计失败'
    } finally {
      if (!disposed && request === sequence) loading.value = false
    }
  }
  function dispose() {
    disposed = true
    sequence++
  }
  return { data, loading, loaded, error, load, dispose }
}

export function percent(value) {
  return typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : '—'
}

export function number(value, digits = 0) {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('zh-CN', { maximumFractionDigits: digits })
    : '—'
}
