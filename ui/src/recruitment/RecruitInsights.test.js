import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import RecruitReviewDetail from './RecruitReviewDetail.vue'
import RecruitInsights from './RecruitInsights.vue'
import { emptyStatistics } from './statistics'

function tagRow(tag, extra = {}) {
  return {
    tag,
    count: 10,
    selected_count: 3,
    suspected_dropped_count: 0,
    drop_exposures: 0,
    source_counts: { first_seen: 2, after_collection: 5, after_refresh: 3 },
    last_seen_at: 1793102400,
    rate: 0.3,
    groups_since_last: 0,
    average_interval: 2.5,
    max_dry_groups: 4,
    suspected_drop_rate: null,
    slots: [1, 2, 3, 4].map((slot) => ({
      slot,
      samples: 25,
      count: 5,
      rate: 0.2,
      last_seen_at: 1793102400
    })),
    ...extra
  }
}

function rareRow(tag, extra = {}) {
  return {
    tag,
    count: 3,
    selected_count: 2,
    suspected_dropped_count: 0,
    drop_exposures: 2,
    source_counts: {},
    last_seen_at: 1793102400,
    rate: 0.03,
    groups_since_last: 2,
    average_interval: 8.5,
    max_dry_groups: 12,
    suspected_drop_rate: null,
    records: [
      {
        slot: 2,
        occurred_at: 1793102400,
        tag_group_id: 'group-a',
        tags: ['高级资深干员', '资深干员', '近战位', '输出', '生存'],
        calculation_known: true,
        selected_tags: ['高级资深干员', '资深干员'],
        result: {
          char_id: 'char_1028_texas2',
          name: '银灰',
          stars: 6,
          observed_at: 1793102500
        }
      }
    ],
    ...extra
  }
}

function makeStats({ withTop = true } = {}) {
  const stats = emptyStatistics()
  stats.generated_at = 1793102400
  stats.coverage.tag_groups = 115
  stats.coverage.complete_tag_groups = 100
  stats.summary.tag_groups = 115
  stats.summary.complete_tag_groups = 100
  stats.summary.results = 60
  stats.tags = [
    tagRow('近战位', { count: 90, rate: 0.9 }),
    tagRow('输出', { count: 60, rate: 0.6 }),
    tagRow('远程位', { count: 10, rate: 0.1 }),
    tagRow('生存', { count: 0, rate: 0, last_seen_at: null, average_interval: null }),
    tagRow('快速复活', {
      count: 2,
      rate: 0.02,
      suspected_dropped_count: 1,
      drop_exposures: 4,
      suspected_drop_rate: 0.25
    })
  ]
  if (withTop) {
    stats.tags.push(tagRow('高级资深干员', { count: 3, rate: 0.03 }))
    stats.rare = [
      rareRow('高级资深干员'),
      rareRow('资深干员', { count: 1, rate: 0.01, average_interval: null, records: [] }),
      rareRow('支援机械', {
        count: 0,
        rate: 0,
        last_seen_at: null,
        groups_since_last: null,
        average_interval: null,
        max_dry_groups: 100,
        records: []
      })
    ]
  } else {
    stats.rare = []
  }
  stats.pairs = [
    {
      tags: ['近战位', '输出'],
      count: 66,
      rate: 0.57,
      conditional_left_rate: 1,
      conditional_right_rate: 0.64
    }
  ]
  stats.refresh = {
    ...stats.refresh,
    confirmed: 28,
    paired: 28,
    unpaired: 2,
    improved: 20,
    equal: 8,
    decreased: 0,
    four_plus_after: 20,
    top_after: 2,
    after_guarantee_samples: 28,
    four_plus_after_rate: 0.714285,
    improved_rate: 0.714285
  }
  stats.daily = {
    timezone: 'Asia/Shanghai',
    days: [
      { date: '2026-10-27', tag_groups: 4, starts: 3, results: 2, top: 0, senior: 1 },
      { date: '2026-10-28', tag_groups: 5, starts: 2, results: 3, top: 2, senior: 0 }
    ],
    truncated: false
  }
  return stats
}

function mount(testProps, act) {
  let page
  const emitted = []
  const Root = {
    ...RecruitInsights,
    props: RecruitInsights.props,
    setup(props, context) {
      page = RecruitInsights.setup(props, {
        attrs: context.attrs,
        slots: context.slots,
        expose: () => {},
        emit: (...args) => emitted.push(args)
      })
      act?.(page)
      return page
    }
  }
  return { app: createSSRApp(Root, testProps), page: () => page, emitted }
}

async function render(testProps, act) {
  const mounted = mount(testProps, act)
  return { html: await renderToString(mounted.app), ...mounted }
}

const baseProps = { loading: false, error: '', scope: '全部历史 · 全部公招位' }

describe('公招词条与刷新统计视图', () => {
  it.each([false, true])('标签页跟随深色设置 %s，保留返回公招统计的入口', async (dark) => {
    const { html } = await render({ ...baseProps, stats: makeStats(), dark })
    expect(html.includes('class="rc-insights is-dark"')).toBe(dark)
    expect(html).toMatch(
      /<nav[^>]*aria-label="面包屑".*返回公招统计.*aria-current="page">标签统计<\/h1>/s
    )
    expect(html).not.toContain('light-dark(')
  })

  it('从词云直接进入详情，不改变已选的对比标签', async () => {
    const props = { ...baseProps, stats: makeStats() }
    const { html, page } = await render(props)
    expect(html).toContain('趋势对比')
    expect(html).toContain('完整识别 100 次')
    expect(html).toContain('输出，出现 60 次，出现率 60%，打开标签详情')
    expect(html).toContain('每日次数')
    expect(html).toContain('每日出现率')
    expect(html).toContain('累计次数')
    expect(html).not.toContain('均线')
    expect(html).not.toContain('查看详情')
    expect(html).not.toMatch(/undefined|NaN/)
    await page().drill('输出')
    expect(page().current.value.tag).toBe('输出')
    expect(page().compared.value).toEqual(['近战位', '远程位'])
    await page().back()
    expect(page().selected.value).toBeUndefined()
    expect(page().visited.value).toBe('输出')
    expect(page().home.value).toBe(true)
  })

  it('排行按分类翻页，在详情中沿相同顺序切换，返回保留页码', async () => {
    const { html, page } = await render({ ...baseProps, stats: makeStats() }, (p) => {
      p.pickView('rank')
      p.changeRank('ability', 1)
    })
    expect(html).toContain('排行分类')
    expect(html).toContain('词缀')
    expect(html).toContain('共 16 个标签')
    expect(html).toContain('2 / 2')
    const p = page()
    const [first, second] = p.pageRows.value
    await p.drill(first.tag)
    expect(p.index.value).toBe(8)
    p.neighbor(1)
    expect(p.current.value.tag).toBe(second.tag)
    await p.back()
    expect(p.rank.value).toBe(1)
    expect(p.home.value).toBe(false)
    expect(p.visited.value).toBe(first.tag)
  })

  it('对比面板允许清空和重新选择，关闭时才更新趋势', async () => {
    const { page } = await render({ ...baseProps, stats: makeStats() })
    const p = page()
    p.openPicker()
    p.toggle('远程位')
    p.toggle('近战位')
    expect(p.compared.value).toHaveLength(2)
    p.dismiss()
    expect(p.compared.value).toEqual([])
    p.openPicker()
    p.toggle('支援机械')
    p.dismiss()
    expect(p.selected.value).toBeUndefined()
    expect(p.compared.value).toEqual(['支援机械'])
  })

  it('明细按完整样本给出次数、来源、选中、掉标签与同时出现的标签', async () => {
    const stats = makeStats()
    const top = stats.tags.find((r) => r.tag === '高级资深干员')
    top.source_counts = { after_refresh: 1, unknown: 2 }
    const { html } = await render({ ...baseProps, stats, tagRequest: { tag: '高级资深干员' } })
    expect(html.match(/aria-label="面包屑"/g)).toHaveLength(1)
    expect(html.match(/class="backArrow"/g)).toHaveLength(1)
    const path = html.match(/<nav[^>]*aria-label="面包屑"[^>]*>(.*?)<\/nav>/s)?.[1]
    expect(path).toMatch(/返回标签统计.*公招统计.*标签统计.*aria-current="page".*高级资深干员/s)
    expect(path).not.toContain('返回公招统计')
    expect(html).toContain('aria-label="下一个标签"')
    expect(html).toContain('出现趋势')
    expect(html).toContain('每日出现次数（左轴）和出现率（右轴）')
    expect(html).toContain('选中次数')
    expect(html).toContain('疑似掉标签')
    expect(html).toContain('公招位分布')
    expect(html).toContain('同时出现的标签')
    expect(html).toContain('出现记录')
    expect(html).toMatch(/来源未知\s*<b[^>]*>2 次/)
    expect(html).toContain('10/27')
    expect(html).toContain('20:00')
    expect(html).toContain('计算标签组合')
    expect(html).not.toMatch(/均线|undefined|NaN/)
    const filtered = await render({
      ...baseProps,
      stats: { ...stats, filters: { slot: 2 } },
      tagRequest: { tag: '快速复活' }
    })
    expect(filtered.html).toContain('2 号位标签来源')
    expect(filtered.html).toContain('25%')
    const ordinary = await render({ ...baseProps, stats, tagRequest: { tag: '输出' } })
    expect(ordinary.html).toContain('66 次')
    const refresh = await renderToString(
      createSSRApp(RecruitReviewDetail, { stats, section: 'refresh' })
    )
    expect(refresh).toContain('保底星级提升比例')
    expect(refresh).toContain('71.43%')
  })

  it('初次读取、完整样本为空和失败时不显示虚构的零出现率，更新失败保留上次结果', async () => {
    const stats = emptyStatistics()
    const skeleton = await render({ ...baseProps, stats, loading: true })
    expect(skeleton.html).toContain('rc-skeleton')
    expect(skeleton.html).not.toContain('暂无完整')
    stats.coverage.tag_groups = 2
    const empty = await render({ ...baseProps, stats })
    expect(empty.html).toContain('所选范围内暂无完整的标签组')
    expect(empty.html).not.toContain('0%')
    const firstError = await render({ ...baseProps, stats, error: '读取公招统计失败' })
    expect(firstError.html).toContain('重新读取')
    expect(firstError.html).not.toContain('所选范围内暂无完整的标签组')
    const stale = await render({ ...baseProps, stats: makeStats(), error: '读取公招统计失败' })
    expect(stale.html).toContain('role="alert"')
    expect(stale.html).toContain('完整识别 100 次')
    expect(stale.html).toContain(baseProps.scope)
  })

  it('只有办公室恢复统计时仍可查看刷新效果', async () => {
    const officeOnly = emptyStatistics()
    officeOnly.office = {
      latest: {
        available: 1,
        capacity: 3,
        observed_at: 1793102400,
        remaining_seconds: 19063,
        progress_percent: 44,
        source: 'office'
      },
      recovered_count: 2,
      estimated_full_seconds: 3600
    }
    const officeHtml = await renderToString(
      createSSRApp(RecruitReviewDetail, { stats: officeOnly, section: 'refresh' })
    )
    expect(officeHtml).toContain('累计恢复')
    expect(officeHtml).toMatch(/>\s*2<small[^>]*>次<\/small>/)
    expect(officeHtml).toContain('刷新次数已满的总时长')
    expect(officeHtml).toContain('1小时')
    expect(officeHtml).not.toContain('1 / 3')
    expect(officeHtml).toContain('所有公招位共用刷新次数')
    officeOnly.office.estimated_full_seconds = 0
    const zero = await renderToString(
      createSSRApp(RecruitReviewDetail, { stats: officeOnly, section: 'refresh' })
    )
    expect(zero).toContain('0 分')
  })
})
