import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, it, expect, vi } from 'vitest'
import {
  dayEvidence,
  dayHires,
  dayHireQuery,
  dayReadout,
  recruitmentDay,
  selectedDay
} from './activity'
import { emptyStatistics } from './statistics'
import RecruitActivity from './RecruitActivity.vue'
import RecruitOperator from './RecruitOperator.vue'
import RecruitDay from './RecruitDay.vue'
import RecruitReviewDetail from './RecruitReviewDetail.vue'

const render = (component, props) => {
  const app = createSSRApp({ render: () => h(component, props) })
  setupCssRenderSsr(app)
  return renderToString(app)
}
const midnight = Date.parse('2026-10-28T00:00:00+08:00') / 1000
const days = [
  {
    date: '2026-10-27',
    starts: 2,
    results: 4,
    top: 1,
    senior: 1,
    four_plus_groups: 1,
    refreshes: 3
  },
  {
    date: '2026-10-28',
    starts: 2,
    results: 0,
    top: 0,
    senior: 0,
    four_plus_groups: 0,
    refreshes: 0
  }
]

function sample() {
  const stats = emptyStatistics()
  stats.daily.days = days
  Object.assign(stats.summary, {
    starts: 4,
    results: 4,
    refreshes: 3,
    known_guarantee_groups: 2,
    four_plus_groups: 1
  })
  const group = {
    slot: 1,
    tag_group_id: 'first',
    occurred_at: midnight - 1,
    tags: ['高级资深干员', '资深干员', '近战位', '输出', '生存']
  }
  stats.rare = [
    { tag: '高级资深干员', records: [group] },
    { tag: '资深干员', records: [{ ...group }] }
  ]
  stats.rewards = {
    account_bound: true,
    details: [
      { name: '砾', slot: 1, occurred_at: midnight - 20, char_id: 'gravel' },
      { name: '能天使', slot: 2, occurred_at: midnight - 2, char_id: 'exu' },
      { name: '白面鸮', slot: 1, occurred_at: midnight, char_id: 'owl' }
    ]
  }
  return stats
}

describe('招募走势和按日查看', () => {
  it('以北京时间零点划分日期，空时间不会落到第一天', () => {
    expect(recruitmentDay(midnight - 1)).toBe('2026-10-27')
    expect(recruitmentDay(midnight)).toBe('2026-10-28')
    expect(recruitmentDay(0)).toBe('1970-01-01')
    for (const value of [null, undefined, -1, Infinity, 1e20])
      expect(recruitmentDay(value)).toBeNull()
  })

  it('当日招募结果从新到旧排列，同一标签组的多个稀有标签合并一次', () => {
    const stats = sample()
    const { results, groups } = dayEvidence(stats, '2026-10-27')
    expect(results.map((row) => row.name)).toEqual(['能天使', '砾'])
    expect(groups.map((row) => row.key)).toEqual(['first'])
    expect(dayEvidence(stats, '2026-10-28').groups).toEqual([])
    expect(dayEvidence({ rare: [] }, '2026-10-27')).toEqual({ groups: [], results: [] })
  })

  it('优先保留所选日期，范围变更后优先展示最近一次获得干员的日期，没有结果时仍可查看招募进度', () => {
    expect(selectedDay([], null)).toBeUndefined()
    expect(selectedDay(days, '2026-10-24')).toBe(days[0])
    expect(selectedDay(days, days[1].date)).toBe(days[1])
    expect(selectedDay([days[1], { date: '2026-10-29' }], null)).toBe(days[1])
  })

  it('走势按当前指标缩放，零次落在基线，日期按钮保留键盘入口', async () => {
    expect(dayReadout(days[0])).toContain('高级资深干员 1 组')
    expect(dayReadout(days[0])).toContain('四星及以上保底 1 组')
    expect(dayReadout({ date: '2026-10-28', results: 0 })).toBe('2026-10-28 · 获得干员 0 名')
    const html = await render(RecruitActivity, { stats: sample(), date: days[0].date })
    expect(html).toContain('plot__chart')
    expect(html).toContain('开始招募 2 次')
    expect(html).toContain('保底 1')
    expect(html).toContain('标签刷新 3 次')
    expect(html).toMatch(/aria-label="2026-10-27[^"]*查看当日明细" tabindex="0"/)
    expect(html.match(/tabindex="0"/g)).toHaveLength(1)
  })

  function chartOptions(rows, extra = {}) {
    const stats = sample()
    stats.daily.days = rows
    let api
    const app = createSSRApp(
      {
        ...RecruitActivity,
        setup(props, ctx) {
          api = RecruitActivity.setup(props, ctx)
          return api
        }
      },
      { stats, ...extra }
    )
    return renderToString(app).then(() => api.option.value)
  }
  it('公招曲线使用整数纵轴，保留零和未知值，只标记所选日期', async () => {
    const rows = [...days, { date: '2026-10-29', results: null }]
    const option = await chartOptions(rows, { date: days[1].date })
    expect(option.yAxis).toMatchObject({ min: 0, minInterval: 1 })
    expect(option.xAxis.data).toEqual(rows.map((day) => day.date))
    expect(option.series[0].data).toEqual([4, 0, null])
    expect(option.series[0].markPoint.data).toEqual([{ coord: [days[1].date, 0] }])
    expect((await chartOptions(rows, { date: rows[2].date })).series[0].markPoint.data).toEqual([])
  })

  it('短期曲线展示采样点，高资只在对应日期的提示中出现', async () => {
    const option = await chartOptions(days)
    expect(option.series[0].showSymbol).toBe(true)
    expect(option.tooltip.formatter([{ dataIndex: 0 }])).toContain('高级资深干员')
    expect(option.tooltip.formatter([{ dataIndex: 1 }])).not.toContain('高级资深干员')
    const long = await chartOptions(
      Array.from({ length: 30 }, (_, i) => ({
        ...days[0],
        date: `2026-11-${String(i + 1).padStart(2, '0')}`
      }))
    )
    expect(long.series).toHaveLength(1)
    expect(long.series[0].showSymbol).toBe(false)
  })

  it('键盘只在现有日期间移动，选中后同步当日明细', async () => {
    const emit = vi.fn()
    let api
    const app = createSSRApp(
      {
        ...RecruitActivity,
        setup(props, ctx) {
          api = RecruitActivity.setup(props, { ...ctx, emit })
          return api
        }
      },
      { stats: sample() }
    )
    await renderToString(app)
    const focus = vi.fn()
    const target = { currentTarget: { previousElementSibling: { focus } } }
    api.step(target, 0, -1)
    expect(emit).not.toHaveBeenCalled()
    api.step(target, 1, -1)
    expect(focus).toHaveBeenCalledOnce()
    expect(emit).toHaveBeenCalledWith('update:date', '2026-10-27')
    api.step(target, 1, 1)
    expect(emit).toHaveBeenCalledTimes(1)
  })

  it('保底未知与实测为零分开显示，加载时提供状态', async () => {
    const stats = emptyStatistics()
    stats.daily = { truncated: true, days }
    const html = await render(RecruitActivity, { stats })
    expect(html).toMatch(/四星及以上保底<\/span>[^]*?<strong[^>]*>—<\/strong>/)
    expect(html).toMatch(/获得干员<\/span>[^]*?<strong[^>]*>0<\/strong>/)
    stats.guarantees.known_groups = 2
    stats.summary.four_plus_groups = 0
    expect(await render(RecruitActivity, { stats })).toMatch(
      /四星及以上保底<\/span>[^]*?<strong[^>]*>0<\/strong>/
    )
    expect(await render(RecruitActivity, { stats, busy: true })).toContain('正在加载招募趋势')
  })

  it('按北京时间和所选时间范围的交集请求招募结果，保留公招位并排除右边界', () => {
    expect(dayHireQuery('2026-10-27')).toEqual({
      kind: 'result_observed',
      start: midnight - 86400,
      end: midnight
    })
    expect(
      dayHireQuery('2026-10-28', { slot: 3, start: midnight + 6, end: midnight + 500 })
    ).toEqual({ kind: 'result_observed', slot: 3, start: midnight + 6, end: midnight + 500 })
    expect(dayHireQuery('2026-10-28', { end: midnight })).toBeNull()
    expect(dayHireQuery('invalid')).toBeNull()
  })

  it('未绑定账号时也能按日查看干员，已有凭证明细不重复，排除重复识别和无效星级', () => {
    const query = dayHireQuery('2026-10-27', { slot: 1 })
    const hire = { name: '砾', stars: 4, char_id: 'gravel' }
    const event = {
      event_id: 'a',
      kind: 'result_observed',
      occurred_at: midnight - 10,
      slot: 1,
      payload: hire
    }
    const rows = [
      event,
      { ...event },
      { ...event, event_id: 'b', payload: { ...hire, name: '古米' }, occurred_at: midnight - 1 },
      { ...event, event_id: 'c', kind: 'result_reobserved' },
      { ...event, event_id: 'd', slot: 2 },
      { ...event, event_id: 'e', occurred_at: midnight },
      { ...event, event_id: 'f', payload: { stars: 0, name: '未知' } },
      { ...event, event_id: 'g', payload: { ...hire, stars: null } }
    ]
    expect(dayHires([], rows, query).map((op) => op.name)).toEqual(['古米', '砾'])
    const known = {
      ...hire,
      slot: 1,
      event_id: 'a',
      occurred_at: midnight - 10,
      green: { min: 30, max: 30 }
    }
    const hires = dayHires([known], rows, query)
    expect(hires).toHaveLength(2)
    expect(hires[1]).toBe(known)
    expect(dayHires([known], rows, null)).toEqual([known])
  })

  it('近期招募结果不完整时仍显示当日总数，末日禁用后一天', async () => {
    const stats = sample()
    const html = await render(RecruitDay, { stats, day: days[0] })
    expect(html).toMatch(/获得 <b[^>]*>4<\/b> 名干员/)
    expect(html).toContain('另有 2 条招募结果缺少干员信息')
    expect(html).toContain('选择日期')
    expect(html).not.toContain('<select')
    expect(html).toMatch(/保底 <b[^>]*>1<\/b> 组/)
    expect(html.match(/计算标签组合/g)).toHaveLength(1)
    expect(html).not.toContain('白面鸮')
    const last = await render(RecruitDay, { stats: { ...stats, rewards: null }, day: days[1] })
    expect(last).toContain('当天暂无招募结果')
    expect(last).toMatch(/<button[^>]*aria-label="后一天"[^>]*disabled/)
  })

  it('干员总次数使用全部观测，近期账号明细按干员标识匹配，位置遵从筛选', async () => {
    const stats = sample()
    stats.filters.slot = 1
    const operator = {
      char_id: 'gravel',
      name: '砾',
      stars: 4,
      count: 9,
      rate: 0.25,
      slots: [
        { slot: 1, count: 9 },
        { slot: 2, count: 0 }
      ]
    }
    stats.operators = [operator]
    stats.rewards.details.push({ name: '砾', char_id: 'different', occurred_at: midnight - 600 })
    const html = await render(RecruitOperator, { stats, operator })
    expect(html).toMatch(/获得 <strong[^>]*>9<\/strong> 次/)
    expect(html).toContain('25.00%')
    expect(html).toContain('1 条凭证明细')
    expect(html).not.toContain('2 号位')
  })

  it('疑似掉标签只统计可核验样本，按疑似次数排列', async () => {
    const stats = emptyStatistics()
    stats.tags = [
      { tag: '近战位', drop_exposures: 3, suspected_dropped_count: 0, suspected_drop_rate: 0 },
      { tag: '远程位', drop_exposures: 0 },
      { tag: '输出', drop_exposures: 4, suspected_dropped_count: 1, suspected_drop_rate: 0.25 }
    ]
    const html = await render(RecruitReviewDetail, { stats, section: 'drops' })
    expect(html).not.toContain('远程位')
    expect(html.indexOf('输出')).toBeLessThan(html.indexOf('近战位'))
    expect(html).toContain('25.00%')
  })
})
