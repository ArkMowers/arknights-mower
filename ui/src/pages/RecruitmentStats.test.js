import { createSSRApp, nextTick } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import RecruitmentStats from './RecruitmentStats.vue'
import { emptyOverview } from '@/recruitment/overview'
import { emptyStatistics } from '@/recruitment/statistics'

const state = vi.hoisted(() => ({ settings: {} }))

vi.mock('@/stores/config', () => ({
  useConfigStore: () => state.settings
}))
vi.mock('naive-ui', async (importOriginal) => {
  const { darkTheme, lightTheme } = await importOriginal()
  const wrapper = {
    inheritAttrs: false,
    setup:
      (_, { slots }) =>
      () =>
        slots.default?.()
  }
  return {
    NAlert: wrapper,
    NButton: wrapper,
    NIcon: wrapper,
    NInput: wrapper,
    NRadioButton: wrapper,
    NRadioGroup: wrapper,
    NSelect: wrapper,
    NPagination: wrapper,
    NDrawer: {
      props: ['show'],
      setup:
        (props, { slots }) =>
        () =>
          props.show ? slots.default?.() : null
    },
    NDrawerContent: wrapper,
    darkTheme,
    lightTheme
  }
})

beforeEach(() => {
  state.settings = {
    recruit_enable: true,
    recruit_gap: 0.5,
    recruitment_permit: 30,
    recruit_auto_5: 2,
    recruit_auto_only5: true,
    recruit_robot: true
  }
})

afterEach(() => {
  vi.useRealTimers()
  delete globalThis.window
  delete globalThis.document
})

function settle() {
  return new Promise((resolve) => setTimeout(resolve, 20))
}

function overviewData() {
  const data = emptyOverview()
  data.generated_at = 1793244633
  data.slots[0] = {
    ...data.slots[0],
    state: 'recruiting',
    observed_at: 1793244400,
    tags: [{ tag: '高级资深干员' }, { tag: '输出' }],
    selected_tags: ['高级资深干员', '输出'],
    duration_minutes: 540,
    expected_finish_at: 1793246400
  }
  data.slots[1] = { ...data.slots[1], state: 'completed', observed_at: 1793244400 }
  data.slots[2] = { ...data.slots[2], state: 'available', observed_at: 1793244400 }
  data.slots[3] = { ...data.slots[3], state: 'locked', observed_at: 1793244400 }
  data.recent_events = [
    {
      id: 3,
      slot: 1,
      kind: 'tags_observed',
      occurred_at: 1793244400,
      payload: { tags: [{ tag: '高级资深干员' }] }
    },
    {
      id: 2,
      slot: 2,
      kind: 'result_observed',
      occurred_at: 1793244300,
      link_status: 'paired',
      payload: { name: '炎熔', stars: 3 }
    },
    { id: 1, slot: 1, kind: 'refresh_confirmed', occurred_at: 1793244200, payload: {} }
  ]
  data.base = {
    generated_at: 1793244633,
    source: 'live',
    observed_at: 1793244400,
    progression_available: true,
    office_level: 3,
    dorm_levels: [5, 5, 5, 5],
    office_plan: { primaries: ['艾雅法拉'], replacements: ['梓兰'] },
    rooms: [
      {
        room: 'contact',
        room_type: 'office',
        label: '人力办公室',
        level: 3,
        operators: [{ name: '梓兰', mood: 20.8, phase: 1, level: 55 }]
      },
      {
        room: 'central',
        room_type: 'control',
        label: '控制中枢',
        level: 5,
        operators: [{ name: '八幡海铃', mood: 21.4, phase: 2, level: 60 }]
      },
      {
        room: 'dormitory_1',
        room_type: 'dormitory',
        label: '1 号宿舍',
        level: 5,
        operators: [{ name: '艾雅法拉', mood: 14.5, phase: 2, level: 90 }]
      }
    ],
    expedited_permit: {
      name: '加急许可',
      item_id: '7002',
      count: 28,
      observed_at: 1793244400,
      source: 'warehouse'
    },
    pool_roster: {
      char_163_hpsts: { owned: false, potential: null },
      char_285_medic2: { owned: true, potential: 6 }
    }
  }
  return data
}

function slotCounts(base = 4) {
  return [1, 2, 3, 4].map((slot) => ({ slot, count: base }))
}

function operatorRow(name, stars, count, extra = {}) {
  return {
    char_id: 'char_' + count,
    name,
    stars,
    count,
    rate: count / 100,
    slots: slotCounts(Math.max(1, Math.round(count / 3))),
    ...extra
  }
}

function tagRow(tag, extra = {}) {
  return {
    tag,
    count: 20,
    rate: 0.17,
    selected_count: 10,
    suspected_dropped_count: 0,
    drop_exposures: 8,
    suspected_drop_rate: null,
    source_counts: { first_seen: 4, after_collection: 10, after_refresh: 6, unknown: 0 },
    average_interval: 5,
    max_dry_groups: 12,
    groups_since_last: 2,
    last_seen_at: 1793244400,
    slots: [1, 2, 3, 4].map((slot) => ({
      slot,
      samples: 40,
      count: 5,
      rate: 0.125,
      last_seen_at: 1793244400
    })),
    ...extra
  }
}

function rareRow(tag, extra = {}) {
  return {
    tag,
    count: 3,
    rate: 0.03,
    groups_since_last: 2,
    average_interval: 8,
    max_dry_groups: 14,
    last_seen_at: 1793244400,
    records: [],
    ...extra
  }
}

function statisticsData(overrides = {}) {
  const stats = emptyStatistics()
  stats.generated_at = 1793244633
  stats.coverage.event_count = 850
  stats.coverage.tag_groups = 115
  stats.coverage.complete_tag_groups = 115
  stats.summary = {
    ...stats.summary,
    tag_groups: 115,
    complete_tag_groups: 115,
    starts: 62,
    results: 72,
    top: 25,
    senior: 20,
    known_guarantee_groups: 115,
    four_plus_groups: 62,
    four_plus_rate: 0.5391,
    five_plus_rate: 0.3217,
    stars: [
      { stars: 1, count: 2, rate: 0.0278 },
      { stars: 2, count: 0, rate: 0 },
      { stars: 3, count: 10, rate: 0.1389 },
      { stars: 4, count: 23, rate: 0.3194 },
      { stars: 5, count: 15, rate: 0.2083 },
      { stars: 6, count: 22, rate: 0.3055 }
    ]
  }
  stats.tags = [
    tagRow('高级资深干员', { rate: 0.03, count: 3 }),
    tagRow('近战位', { count: 90, rate: 0.78 }),
    tagRow('输出', { count: 60, rate: 0.52 })
  ]
  stats.pairs = [
    {
      tags: ['近战位', '输出'],
      count: 66,
      rate: 0.57,
      conditional_left_rate: 1,
      conditional_right_rate: 0.64
    }
  ]
  stats.rare = [rareRow('高级资深干员'), rareRow('资深干员'), rareRow('支援机械')]
  stats.operators = [
    operatorRow('能天使', 6, 12),
    operatorRow('白面鸮', 5, 12),
    operatorRow('砾', 4, 14)
  ]
  stats.rewards = {
    account_bound: true,
    certificates: {
      green: { min: 686, max: 752 },
      yellow: { min: 226, max: 304 },
      token_value: { green: 16, yellow: 66, eligible_results: 18, unknown_results: 54 }
    },
    details: [
      {
        event_id: 'event-1',
        occurred_at: 1793244400,
        slot: 3,
        char_id: 'char_2',
        name: '砾',
        stars: 4,
        green: { min: 30, max: 30 },
        yellow: { min: 0, max: 0 }
      }
    ]
  }
  stats.inventory = {
    account_known: true,
    items: [
      { name: '高级凭证', count: 188, observed_at: 1793244400 },
      { name: '资质凭证', count: 16520, observed_at: 1793244400 },
      { name: '招聘许可', count: 39, observed_at: 1793244400 }
    ]
  }
  stats.office = {
    latest: {
      available: 2,
      capacity: 3,
      progress_percent: 58,
      source: 'office',
      observed_at: 1793244400
    },
    recovered_count: 14
  }
  stats.daily = {
    timezone: 'Asia/Shanghai',
    truncated: false,
    days: [
      { date: '2026-10-27', tag_groups: 4, starts: 2, results: 2, top: 1, senior: 0 },
      { date: '2026-10-28', tag_groups: 5, starts: 3, results: 2, top: 0, senior: 1 }
    ]
  }
  stats.opportunities = { ...stats.opportunities, manual_retained_groups: 5 }
  return { ...stats, ...overrides }
}

const MANUAL_TAGS = ['高级资深干员', '资深干员', '近战位', '输出', '生存']

function combination(tags, stars, name) {
  return { tags, stars, candidates: [{ char_id: 'char_' + stars, name, stars }] }
}

function manualItem(overrides = {}) {
  return {
    id: 1,
    slot: 3,
    status: 'awaiting_choice',
    reason: 'manual_rare_tag',
    tag_group_id: 'group-one',
    tags: [...MANUAL_TAGS],
    observed_at: 1793244400,
    expected_star: null,
    selected_tags: null,
    duration_minutes: null,
    combinations: [
      combination(['高级资深干员', '输出'], 6, '银灰'),
      combination(['资深干员', '输出'], 5, '临光')
    ],
    recommended: combination(['高级资深干员', '输出'], 6, '银灰'),
    status_detail: null,
    created_at: 1793244400,
    updated_at: 1793244400,
    ...overrides
  }
}

function manualData(items = [manualItem()]) {
  return { generated_at: 1793244400, items }
}

function queuedItem(overrides = {}) {
  return manualItem({
    status: 'queued',
    selected_tags: ['高级资深干员', '输出'],
    expected_star: 6,
    duration_minutes: 540,
    ...overrides
  })
}

function createAxios(options = {}) {
  const handlers = {
    overview: options.overview || (() => overviewData()),
    statistics: options.statistics || (() => statisticsData()),
    account: options.account || (() => ({ binding: null, accounts: [] })),
    manual: options.manual || (() => manualData())
  }
  return {
    get: vi.fn(async (url, config) => {
      const path = String(url)
      if (path.includes('/recruitment/overview')) return { data: handlers.overview(config) }
      if (path.includes('/recruitment/statistics')) return { data: handlers.statistics(config) }
      if (path.includes('/recruitment/account')) return { data: handlers.account(config) }
      if (path.includes('/recruitment/manual')) return { data: handlers.manual(config) }
      if (path.includes('/recruitment/events')) {
        return { data: { events: [], next_cursor: 0, has_more: false } }
      }
      throw new Error('未预期的 GET ' + path)
    }),
    post: options.post || vi.fn(async () => ({ data: { item: queuedItem(), scheduled: false } })),
    delete:
      options.delete || vi.fn(async () => ({ data: { item: manualItem({ status: 'cancelled' }) } }))
  }
}

function statisticsParams(config) {
  return (config && config.params) || {}
}

async function render(options = {}) {
  const axios = options.axios || createAxios(options)
  let page
  const app = createSSRApp({
    ...RecruitmentStats,
    async setup(props, context) {
      page = RecruitmentStats.setup(props, context)
      await page.load()
      if (options.act) await options.act(page, axios)
      return page
    }
  })
  app.provide('axios', axios)
  const html = await renderToString(app)
  return { html, page, axios }
}

async function renderWithWindow(search, options = {}) {
  globalThis.window = {
    location: { search, href: 'http://127.0.0.1:5179/record/recruitment' + search },
    history: { replaceState: vi.fn(), state: null }
  }
  try {
    return await render(options)
  } finally {
    delete globalThis.window
  }
}

describe('公招统计页面', () => {
  it('刷新后未读到次数时不沿用旧统计，读到零次后显示零次', async () => {
    const { page, html } = await render({
      act(page) {
        expect(page.liveOffice.value.latest.available).toBe(2)
        page.slotActions.state.value = { office: null }
      }
    })
    expect(page.liveOffice.value.latest).toBeNull()
    expect(page.liveOffice.value.recovered_count).toBe(14)
    expect(html).toContain('未读取')
    page.slotActions.state.value = {
      office: { observed_at: 1793244500, available: 0, capacity: 3 }
    }
    expect(page.liveOffice.value.latest.available).toBe(0)
  })

  it('高资提示与标签共用六星色，同组的资深干员保留五星色', async () => {
    const { html } = await render({ manual: () => manualData([manualItem()]) })
    expect(html).toMatch(/发现<strong[^>]*var\(--rc-star-6\)[^>]*>「高级资深干员」/)
    expect(html).toMatch(/<span[^>]*var\(--rc-star-6\)[^>]*>高级资深干员<\/span>/)
    expect(html).toMatch(/<span[^>]*var\(--rc-star-5\)[^>]*>资深干员<\/span>/)
  })

  it('招募中的头像底色与保底星级一致，未选标签时按招募时长判断', async () => {
    const data = overviewData()
    data.slots = [['快速复活'], []].map((tags, i) => ({
      slot: i + 1,
      state: 'recruiting',
      observed_finish_at: Date.now() / 1000 + 1800,
      duration_minutes: 540,
      selected_tags: tags
    }))
    const { html } = await render({ overview: () => data, manual: () => manualData([]) })
    const slots = html.match(/<article[^>]*class="live-slot[^>]*>[\s\S]*?<\/article>/g)
    for (const [index, stars] of [4, 3].entries()) {
      expect(slots[index]).toContain(`--forecast-color:var(--rc-star-${stars})`)
      expect(slots[index]).toContain(`aria-label="${stars}星"`)
    }
  })

  it('只读到剩余时间时保留招募进度条和独立的检查入口', async () => {
    const data = overviewData()
    data.slots[0] = { slot: 1, state: 'recruiting', observed_finish_at: Date.now() / 1000 + 1800 }
    const { html } = await render({ overview: () => data, manual: () => manualData([]) })
    expect(html).toContain('data-permit="check"')
    expect(html.indexOf('data-permit="check"')).toBeLessThan(html.indexOf('data-permit="hire"'))
    expect(html).not.toContain('class="slot-check"')
    expect(html).toMatch(/class="[^"]*\bindeterminate\b[^"]*"/)
    expect(html).not.toContain('scaleX(NaN)')
  })
  it('按主题切换历史统计，默认展示干员与凭证，独立显示最新公招位和物资', async () => {
    const { html, page } = await render({ manual: () => manualData([manualItem()]) })
    expect(page.view.value).toBe('overview')
    expect(html).toContain('公招统计')
    expect(html).toContain('aria-label="打开公招设置"')
    expect(html).toContain('id="recruit-resources"')
    expect(html).not.toContain('物资与设置')
    expect(html).toContain('自动公招已开启')
    expect(html).toContain('上次读取')
    expect(html).toContain('重新读取已保存的公招数据')
    expect(html).toContain('招聘许可达到 30 张时才自动招募')
    expect(html).toContain('招聘许可')
    expect(html).toContain('39')
    expect(html).toContain('加急许可')
    expect(html).toContain('28')
    expect(html).toContain('高级凭证')
    expect(html).toContain('188')
    expect(html).toContain('资质凭证')
    expect(html).toContain('16,520')
    expect(html).toContain('data-tip="自动公招已开启\n检查间隔 0.5 小时')
    expect(html).toContain('选择标签')
    expect(html).toContain('当前公招')
    expect(html).toContain('人力办公室</h2>')
    expect(html).toContain('联络效率')
    expect(html).toContain('心情消耗减免')
    expect(html).toContain('排班编辑器')
    expect(html).not.toContain('查看明细')
    expect(html).toContain('招募趋势')
    expect(html).toContain('招募结果</h2>')
    expect(html).toContain('获得干员')
    expect(html).toContain('重复获得也计入总数')
    expect(html).toContain('历史统计')
    const metrics = html.match(/<button[^>]*class="metric"[^>]*>[\s\S]*?<\/button>/g)
    expect(metrics.map((item) => item.replace(/<[^>]*>|\s/g, ''))).toEqual([
      '获得干员72名',
      '开始招募62次',
      '四星及以上保底62组',
      '标签刷新0次'
    ])
    expect(html).not.toContain('标签与招募结果</h2>')
    expect(html).toContain('凭证估算')
    expect(html).not.toContain('确认招募')
    expect(html.match(/class="live__name"[^>]*>\d 号位/g)?.map((s) => s.slice(-4))).toEqual([
      '1 号位',
      '2 号位',
      '3 号位',
      '4 号位'
    ])
  })

  it.each([
    ['usage', '开始招募', '公招位使用率估算'],
    ['quality', '四星及以上保底', '四星及以上保底组合'],
    ['refresh', '标签刷新', '刷新次数的恢复与消耗'],
    ['drops', '四星及以上保底', '各标签与招募结果的对照']
  ])('从 %s 进入时趋势与明细对应同一主题', async (section, label, title) => {
    const { html } = await renderWithWindow('?view=' + section)
    expect(html).toContain(label + '，可用左右方向键切换日期')
    expect(html).toContain(title)
    expect(html).not.toContain('id="haul-title"')
    expect(html).not.toContain('凭证估算</h2>')
  })

  it('从当天记录看干员保留所选主题，前往凭证时切到结果', async () => {
    const { html, page } = await render({
      act: (page) => {
        page.topic.value = 'usage'
        page.openOperator({ name: '砾', stars: 4, event_id: 'selected' }, {})
      }
    })
    expect(html).toContain('rc-day-profile')
    expect(html).toContain('公招位使用率估算')
    expect(page.topic.value).toBe('usage')
    page.openLedger()
    expect(page.topic.value).toBe('results')
    expect(page.ledgerOpen.value).toBe(true)
  })

  it('顶部直达标签统计，支援机械的潜能放在该标签下', async () => {
    const main = await render()
    expect(main.html).not.toContain('公招位与潜能')
    expect(main.html).toContain('标签统计')
    const details = await render({
      statistics: () => statisticsData({ tags: [tagRow('支援机械', { count: 1 })] }),
      act: (page) => page.openInsights('支援机械')
    })
    expect(details.html).toContain('支援机械潜能')
    expect(details.html).toContain('出现趋势')
    expect(details.html).not.toContain('recruit-slots-heading')
  })

  it('打开公招位能查看刷新进度、进驻干员和支援机械潜能', async () => {
    const { html } = await renderWithWindow('?view=slots')
    expect(html).toContain('人力办公室</h2>')
    expect(html).toContain('live__row')
    expect(html).toContain('支援机械潜能</h2>')
    expect(html).toContain('梓兰')
    expect(html).toMatch(/<strong[^>]*>155<\/strong><small[^>]*>%<\/small>/)
    expect(html).toContain('心情 20.8 / 24')
    expect(html).toContain('八幡海铃')
    expect(html).toContain('艾雅法拉')
    expect(html).not.toContain('确认招募')
  })

  it('从公招位详情进入待选组合，返回后保留公招面板，办公室始终只显示一次', async () => {
    const details = await renderWithWindow('?view=slots', {
      act: (page) => {
        page.openPending(3)
        page.closePending()
      }
    })
    expect(details.html).toContain('人力办公室</h2>')
    expect(details.html).toContain('live__row')
    expect(details.html.match(/人力办公室<\/h2>/g)).toHaveLength(1)
    expect(details.html).not.toContain('确认招募')
    const selecting = await renderWithWindow('?view=slots', {
      act: (page) => {
        page.openPending(3)
      }
    })
    expect(selecting.html).toContain('确认招募')
    expect(selecting.html).toContain('人力办公室</h2>')
    expect(selecting.html).toContain('live__row')
  })

  it('点击公招位只打开该位置的待办，切换到排队项时不能重新选择', async () => {
    const manual = () => manualData([manualItem(), queuedItem({ id: 7, slot: 1 })])
    const { html, page } = await render({ manual, act: (page) => page.openPending(3) })
    expect(page.view.value).toBe('overview')
    expect(page.manualSlot.value).toBe(3)
    expect(page.manualOpen.value).toBe(true)
    expect(html).toContain('id="recruit-manual-slot-3"')
    expect(html).not.toContain('id="recruit-manual-slot-1"')
    expect(html).toContain('3 号位 · 选择标签')
    expect(html).toContain('确认招募')
    const queued = await render({ manual, act: (page) => page.openPending(1) })
    expect(queued.html).toContain('等待执行')
    expect(queued.html).toContain('请求立即招募')
    expect(queued.html).not.toContain('确认招募')
    const cleared = await render({
      manual: () => manualData([]),
      act: (page) => page.openPending(3)
    })
    expect(cleared.html).toContain('暂无待处理的标签')
  })

  it('各入口直接打开相应明细，支持跨明细送入标签计算，非法入口回落报表', async () => {
    const results = await render({ act: (page) => page.openResults() })
    expect(results.page.view.value).toBe('overview')
    expect(results.html).not.toContain('haul__toggle')
    expect(results.html).toContain('按星级筛选干员')
    expect(results.html).toContain('haul__search')
    expect(results.html).not.toContain('ledger__body')

    const insights = await render({ act: (page) => page.openInsights('近战位') })
    expect(insights.page.view.value).toBe('insights')
    expect(insights.html).toContain('出现趋势')
    expect(insights.html).toContain('同时出现的标签')
    expect(insights.html).toContain('每日出现次数（左轴）和出现率（右轴），近战位')
    expect(insights.html).toContain('66 次')
    expect(insights.html).not.toContain('保底星级提升比例')
    const day = await render({
      act: (page) => {
        page.selectedDate.value = '2026-10-27'
      }
    })
    expect(day.html).toContain('当日记录')
    expect(day.html).toContain('2026-10-27')
    expect(day.page.day.value.date).toBe('2026-10-27')
    const ledger = await render({ act: (page) => page.openLedger() })
    expect(ledger.html).toContain('凭证获取规则')
    expect(ledger.html).not.toContain('保底星级提升比例')
    expect(ledger.html).not.toContain('公招位使用率估算')

    const calc = await render({
      act: (page) => page.openCalculator(['生存', '重装干员'])
    })
    expect(calc.page.view.value).toBe('calculator')
    expect(calc.page.calculatorTags.value).toEqual(['生存', '重装干员'])
    expect(calc.html).toContain('aria-label="查询方式"')
    expect(calc.html).toContain('火神')
    expect(calc.html).toMatch(/data-tip="未持有"[^>]*>NEW<\/span>/)

    const records = await render({ act: (page) => page.selectView('records') })
    expect(records.page.view.value).toBe('records')
    expect(records.html).toContain('aria-label="记录视图"')
    expect(records.html).toContain('按时间')
    expect(records.html).toContain('按公招位')
    expect(records.html).not.toContain('记录说明')
    expect(records.html).not.toContain('统计账号</h2>')
    expect(ledger.html).toContain('统计账号')

    const invalid = await render({ act: (page) => page.selectView('bogus') })
    expect(invalid.page.view.value).toBe('overview')
  })

  it('报表默认按近三十天读取一次，筛选失败保留成功时的范围，查看全部历史同时清除两项筛选', async () => {
    let failStatistics = false
    const axios = createAxios({
      statistics: (config) => {
        if (failStatistics) throw new Error('网络不可用')
        const params = statisticsParams(config)
        const stats = statisticsData({
          filters: {
            start: params.start ?? null,
            end: params.end ?? null,
            slot: params.slot ?? null
          }
        })
        if (params.start || params.slot) {
          stats.summary.results = 5
        }
        return stats
      }
    })
    const { page, axios: client } = await render({ axios })
    const statisticsCalls = () =>
      client.get.mock.calls.filter(([url]) => String(url).includes('/recruitment/statistics'))
    expect(statisticsCalls()).toHaveLength(1)
    const month = statisticsParams(statisticsCalls()[0][1])
    expect(month.end - month.start).toBe(30 * 86400)
    expect(page.range.value).toBe('30')

    page.selectView('results')
    page.selectRange('7')
    await settle()
    page.selectSlot(2)
    await settle()
    expect(page.stats.value.summary.results).toBe(5)
    expect(statisticsCalls()).toHaveLength(3)
    const week = statisticsParams(statisticsCalls().at(-1)[1])
    expect(week.end - week.start).toBe(7 * 86400)
    expect(week.slot).toBe(2)

    failStatistics = true
    page.selectRange('30')
    await settle()
    expect(page.stats.value.summary.results).toBe(5)
    expect(page.statsState.error.value).toBe('读取公招统计失败')
    expect(page.statsScope.value).toBe('近 7 天 · 2 号位')
    failStatistics = false
    page.showAll()
    await settle()
    expect(statisticsCalls()).toHaveLength(5)
    expect(statisticsParams(statisticsCalls().at(-1)[1])).toEqual({})
    expect(page.statsScope.value).toBe('全部历史 · 全部公招位')
    expect(page.stats.value.summary.results).toBe(72)
  })

  it('首次统计与总览读取失败均给出错误横幅与重试入口，手动选择提交/取消与并发防重完整工作', async () => {
    let overviewCalls = 0
    const failAxios = createAxios({
      overview: () => {
        overviewCalls += 1
        if (overviewCalls === 1) throw new Error('离线')
        return overviewData()
      },
      statistics: () => {
        throw new Error('网络不可用')
      }
    })
    const failed = await render({ axios: failAxios })
    await settle()
    expect(failed.html).toContain('读取公招位和招募记录失败')
    expect(failed.html).toContain('读取公招统计失败')
    expect(failed.html).toContain('重新读取')
    expect(failed.html).toContain('重试')
    expect(failed.html).not.toContain('所选范围内暂无招募记录')

    // 并发防重与手动提交成功
    let release
    const post = vi.fn(
      () =>
        new Promise((resolve) => {
          release = resolve
        })
    )
    const del = vi.fn(async () => ({ data: { item: queuedItem() } }))
    const concurrent = await render({
      manual: () => manualData([manualItem()]),
      post,
      delete: del
    })
    const first = concurrent.page.applyManual({ id: 1, tags: ['高级资深干员', '输出'] })
    await settle()
    expect(concurrent.page.manualState.saving.value).toBe(true)
    await concurrent.page.applyManual({ id: 1, tags: ['输出'] })
    await concurrent.page.cancelManual(1)
    expect(del).not.toHaveBeenCalled()
    expect(post).toHaveBeenCalledTimes(1)
    release({ data: { item: queuedItem(), scheduled: false } })
    await first
    expect(concurrent.page.manualActions.forSlot(3)).toMatchObject({
      id: 1,
      scheduled: false,
      tone: 'info',
      slot: 3,
      text: '已保存所选标签。下次公招时，Mower 会先核对标签再尝试招募。'
    })

    // 删除忽略
    const remove = vi.fn(async () => ({
      data: { item: manualItem({ status: 'cancelled' }) }
    }))
    const cancelled = await render({
      manual: () => manualData([manualItem()]),
      delete: remove,
      act: async (view) => {
        await view.cancelManual(1)
      }
    })
    expect(String(cancelled.axios.delete.mock.calls[0][0])).toContain('/recruitment/manual/1')
    expect(cancelled.page.manualItems.value).toHaveLength(0)
  })

  it('两个公招位共用一次确认读取，逐个匹配标签组，既不重复提交也不误认其他招募', async () => {
    vi.useFakeTimers()
    const first = queuedItem({ id: 4, slot: 1, tag_group_id: 'A' })
    const second = queuedItem({ id: 6, slot: 2, tag_group_id: 'B' })
    const data = overviewData()
    Object.assign(data.slots[0], { link_status: 'same_run', tag_group_id: 'A' })
    Object.assign(data.slots[1], {
      state: 'recruiting',
      link_status: 'same_run',
      tag_group_id: 'C'
    })
    let active = [first, second]
    const manual = vi.fn(() => manualData(active))
    const overview = vi.fn(() => data)
    const post = vi.fn(async (_url, { id }) => ({
      data: { item: active.find((row) => row.id === id), scheduled: true }
    }))
    const { page } = await render({ manual, overview, post })
    for (const id of [4, 6, 4]) await page.applyManual({ id, tags: ['输出'] })
    expect(post).toHaveBeenCalledTimes(2)
    page.openPending(1)
    expect(page.selectedFeedback.value.scheduled).toBe(true)
    page.openPending(2)
    expect(page.selectedFeedback.value.scheduled).toBe(true)
    active = []
    overview.mockClear()
    manual.mockClear()
    await vi.advanceTimersByTimeAsync(1500)
    expect(manual).toHaveBeenCalledTimes(1)
    expect(overview).toHaveBeenCalledTimes(1)
    expect(page.manualActions.forSlot(1)).toMatchObject({
      tone: 'success',
      text: '1 号位已开始招募'
    })
    expect(page.selectedFeedback.value).toMatchObject({ tone: 'info' })
    expect(page.selectedFeedback.value.text).toContain('未能确认')
    await vi.advanceTimersByTimeAsync(6000)
    expect(manual).toHaveBeenCalledTimes(1)
  })

  it('手动更新识别招聘许可不足和更换标签组，不把之前的反馈留给新选择', async () => {
    vi.useFakeTimers()
    let active = [queuedItem()]
    const post = vi.fn(async () => ({ data: { item: active[0], scheduled: true } }))
    const { page } = await render({ manual: () => manualData(active), post })
    page.openPending(3)
    await page.applyManual({ id: 1, tags: ['输出'] })
    active = [queuedItem({ status_detail: 'no_permit' })]
    await page.refreshAll()
    expect(page.selectedFeedback.value).toBeNull()
    await page.applyManual({ id: 1, tags: ['输出'] })
    active = [manualItem({ id: 9 })]
    await page.checkPending()
    expect(page.selectedFeedback.value).toBeNull()
    page.resetPending()
    expect(page.manualItems.value).toHaveLength(0)
    expect(page.manualOpen.value).toBe(false)
    expect(page.manualActions.forSlot(3)).toBeNull()
  })

  it('缺少同次招募确认时不宣告成功，读取失败不会沿用历史确认', async () => {
    vi.useFakeTimers()
    const data = overviewData()
    Object.assign(data.slots[2], {
      state: 'recruiting',
      tag_group_id: 'group-one',
      link_status: 'same_run'
    })
    let active = [queuedItem()]
    const overview = vi.fn(() => data)
    const post = vi.fn(async () => ({ data: { item: active[0], scheduled: true } }))
    const { page } = await render({ manual: () => manualData(active), overview, post })
    await page.applyManual({ id: 1, tags: ['输出'] })
    active = []
    overview.mockImplementationOnce(() => {
      throw new Error('离线')
    })
    await page.checkPending()
    expect(page.manualActions.forSlot(3).scheduled).toBe(true)
    data.slots[2].link_status = 'recovered_unverified'
    await page.checkPending()
    expect(page.manualActions.forSlot(3).text).toContain('未能确认')
  })

  it('等待确认的读取有次数上限，超时不自动再次提交', async () => {
    vi.useFakeTimers()
    const manual = vi.fn(() => manualData([queuedItem()]))
    const post = vi.fn(async () => ({ data: { item: queuedItem(), scheduled: true } }))
    const { page } = await render({ manual, post })
    await page.applyManual({ id: 1, tags: ['输出'] })
    manual.mockClear()
    await vi.advanceTimersByTimeAsync(90000)
    expect(manual).toHaveBeenCalledTimes(20)
    expect(post).toHaveBeenCalledTimes(1)
    expect(page.manualActions.forSlot(3).scheduled).toBe(false)
  })

  it('空报表保留当前公招位、完整历史入口和计算器，截断的图表标明范围', async () => {
    const empty = await render({ statistics: () => emptyStatistics() })
    expect(empty.html).toContain('所选范围内暂无招募记录')
    expect(empty.html).toContain('查看全部历史')
    expect(empty.html).toContain('当前公招')
    expect(empty.html).toContain('公招计算')
    expect(empty.html).not.toContain('招募结果</h2>')
    expect(empty.html).toContain('账号与规则')
    const stats = statisticsData()
    stats.daily.truncated = true
    const limited = await render({ statistics: () => stats })
    expect(limited.html).toContain('图表只显示最近 2 天，合计按所选范围计算')
  })

  it('旧的明细链接在报表中原地展开，对象筛选使用当前统计范围', async () => {
    const results = await renderWithWindow('?view=results')
    expect(results.page.view.value).toBe('overview')
    expect(results.html).not.toContain('haul__toggle')
    expect(results.html).toContain('haul__search')
    const records = await render({
      act: (page) => page.openRecords({ kind: 'results', name: '砾' })
    })
    expect(records.page.recordFocus.value.name).toBe('砾')
    expect(records.page.recordFocus.value.filters).toEqual(records.page.stats.value.filters)
    expect(records.html).toContain('相关记录</h2>')
    expect(records.html).toContain('清除筛选')
  })

  it('面包屑保留标签统计的来源，允许直接回到公招统计', async () => {
    const { html, page } = await render({
      act(view) {
        view.openInsights('近战位')
        view.openRecords({ kind: 'tags', name: '近战位' })
      }
    })
    const path = html.match(/<nav[^>]*aria-label="面包屑"[^>]*>(.*?)<\/nav>/s)?.[1]
    expect(path).toContain('aria-label="返回标签统计"')
    expect(path).toMatch(/公招统计.*标签统计.*aria-current="page".*招募记录/s)
    page.goBack()
    expect(page.view.value).toBe('insights')
    expect(page.tagRequest.value.tag).toBe('近战位')
    page.openCalculator(['近战位'])
    page.goBack('overview')
    expect(page.view.value).toBe('overview')
  })

  it('从计算器返回保留报表选择、token、窗口参数和锚点，不重复读取数据', async () => {
    const location = new URL(
      'http://127.0.0.1:5179/record/recruitment?token=local-test-token&instance_name=example&window_shell=1&view=calculator#pending'
    )
    const replaceState = vi.fn()
    globalThis.window = { location, history: { replaceState, state: { current: 'recruitment' } } }
    const { page, axios, html } = await render()
    expect(page.view.value).toBe('calculator')
    expect(html).toContain('aria-label="返回公招统计"')
    expect(html).toMatch(
      /<nav[^>]*aria-label="面包屑"[^>]*>.*公招统计.*aria-current="page".*公招计算.*<\/nav>/s
    )
    expect(html).toContain('aria-label="查询方式"')
    const count = axios.get.mock.calls.length
    page.selectedDate.value = '2026-10-27'
    page.goBack()
    await nextTick()
    expect(page.day.value.date).toBe('2026-10-27')
    expect(page.view.value).toBe('overview')
    expect(axios.get).toHaveBeenCalledTimes(count)
    const destination = replaceState.mock.calls.at(-1)[2]
    expect(destination.pathname).toBe('/record/recruitment')
    expect(Object.fromEntries(destination.searchParams)).toEqual({
      token: 'local-test-token',
      instance_name: 'example',
      window_shell: '1',
      view: 'overview'
    })
    expect(destination.hash).toBe('#pending')
  })
})
