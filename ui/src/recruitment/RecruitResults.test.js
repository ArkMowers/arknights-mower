import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import { describe, expect, it, vi } from 'vitest'
import RecruitLedger from './RecruitLedger.vue'
import RecruitAccount from './RecruitAccount.vue'
import RecruitReviewDetail from './RecruitReviewDetail.vue'
import RecruitResults from './RecruitResults.vue'
import { emptyStatistics } from './statistics'

vi.mock('./RecruitDrawer.vue', () => ({
  default: {
    props: ['show'],
    setup:
      (props, { slots }) =>
      () =>
        props.show ? slots.default?.() : null
  }
}))

const ACCOUNT_KEY = 'a'.repeat(64)

function sampleStars() {
  return [
    { stars: 1, count: 2, rate: 0.0278 },
    { stars: 2, count: 0, rate: 0 },
    { stars: 3, count: 10, rate: 0.12 },
    { stars: 4, count: 23, rate: 0.28 },
    { stars: 5, count: 15, rate: 0.18 },
    { stars: 6, count: 22, rate: 0.27 }
  ]
}

function sampleSlots() {
  return [
    { slot: 1, count: 5 },
    { slot: 2, count: 4 },
    { slot: 3, count: 4 },
    { slot: 4, count: 0 }
  ]
}

function sampleStats() {
  const stats = emptyStatistics()
  stats.generated_at = 1793244633
  stats.summary.tag_groups = 115
  stats.summary.complete_tag_groups = 115
  stats.summary.results = 72
  stats.summary.four_plus_rate = 0.5391
  stats.summary.five_plus_rate = 0.3217
  stats.summary.stars = sampleStars()
  stats.operators = [
    { char_id: 'char_1', name: '砾', stars: 4, count: 14, rate: 0.1944, slots: sampleSlots() },
    { char_id: 'char_2', name: '能天使', stars: 6, count: 12, rate: 0.1667, slots: sampleSlots() },
    { char_id: 'char_3', name: '白面鸮', stars: 5, count: 12, rate: 0.1667, slots: sampleSlots() }
  ]
  stats.outcomes = {
    ...stats.outcomes,
    results: 72,
    paired: 60,
    unpaired: 12,
    expected_known_results: 60,
    above_guarantee: 6,
    below_guarantee: 1,
    four_plus_to_three: 1,
    non_guarantee_samples: 24,
    no_guarantee_four: 3,
    no_guarantee_four_rate: 0.125,
    no_guarantee_five: 0,
    no_guarantee_five_rate: 0,
    suspected_drop_results: 1,
    drop_eligible_results: 44,
    drop_unknown_results: 4,
    suspected_drop_rate: 0.0227
  }
  stats.guarantees = {
    ...stats.guarantees,
    known_groups: 115,
    unknown_groups: 0,
    star_counts: { 1: 0, 2: 0, 3: 53, 4: 25, 5: 12, 6: 25 },
    four_plus_groups: 62,
    five_plus_groups: 37
  }
  stats.slot_usage = {
    total: { observed_seconds: 86400, recruiting_seconds: 64800, utilization_rate: 0.75 },
    slots: [
      { slot: 1, recruiting_seconds: 18000, utilization_rate: 0.8 },
      { slot: 2, recruiting_seconds: 18000, utilization_rate: 0.8 },
      { slot: 3, recruiting_seconds: 16200, utilization_rate: 0.7 },
      { slot: 4, recruiting_seconds: 12600, utilization_rate: 0.7 }
    ]
  }
  stats.rewards = {
    account_bound: true,
    certificates: {
      green: { min: 686, max: 752 },
      yellow: { min: 226, max: 304 },
      token_value: { green: 16, yellow: 66, eligible_results: 18, unknown_results: 54 },
      exchange_green: null,
      exchange_yellow: null
    },
    details: [
      {
        event_id: 'event-1',
        occurred_at: 1793244633,
        slot: 3,
        char_id: 'char_1',
        name: '砾',
        stars: 4,
        green: { min: 30, max: 30 },
        yellow: { min: 0, max: 0 }
      },
      {
        event_id: 'event-2',
        occurred_at: 1793242800,
        slot: 2,
        char_id: 'char_2',
        name: '能天使',
        stars: 6,
        green: { min: 0, max: 0 },
        yellow: { min: 15, max: 15 }
      }
    ]
  }
  stats.inventory = {
    account_known: false,
    items: [
      { name: '高级凭证', count: 188, observed_at: 1793242833 },
      { name: '资质凭证', count: 16520, observed_at: null },
      { name: '招聘许可', count: null, observed_at: null }
    ]
  }
  stats.current_potential = {
    source: 'skland',
    available: true,
    observed_at: 1793242833,
    account_known: true,
    full_potential: 1,
    owned: 2,
    robots: [
      { char_id: 'robot1', name: 'Lancet-2', owned: true, potential: 6, remaining: 0 },
      { char_id: 'robot2', name: 'Castle-3', owned: true, potential: 4, remaining: 2 },
      { char_id: 'robot3', name: 'THRM-EX', owned: false, potential: null, remaining: null }
    ]
  }
  return stats
}

function sampleAccount() {
  return {
    binding: null,
    accounts: [
      {
        account_key: ACCOUNT_KEY,
        label: '示例账号 · 渠道 1',
        snapshot_count: 30,
        latest_observed_at: 1793242833,
        bound_at: 1790739033
      }
    ]
  }
}

// 账号选择框是 Naive UI 的 NSelect，服务端渲染时需要 css-render 的 SSR 适配。
function ssrApp(...args) {
  const app = createSSRApp(...args)
  setupCssRenderSsr(app)
  return app
}

const render = (props) => renderToString(ssrApp({ render: () => h(RecruitResults, props) }))

const ledger = (props) =>
  renderToString(ssrApp({ render: () => h(RecruitLedger, { expanded: true, ...props }) }))
const review = (stats, section) =>
  renderToString(ssrApp({ render: () => h(RecruitReviewDetail, { stats, section }) }))

function renderWithState(props, configure, component = RecruitResults) {
  const emit = vi.fn()
  let page
  const app = ssrApp(
    {
      ...component,
      setup(innerProps, context) {
        page = component.setup(innerProps, { ...context, emit })
        configure(page)
        return page
      }
    },
    props
  )
  return renderToString(app).then((html) => ({ html, page, emit }))
}

describe('招募结果与凭证账本视图', () => {
  it('卡片内按获得次数分页，搜索和排序直接可用', async () => {
    const stats = sampleStats()
    stats.operators.push(
      ...Array.from({ length: 5 }, (_, i) => ({ name: '干员' + i, stars: 3, count: 1 }))
    )
    const compact = await render({ stats })
    expect(compact).toContain('按星级筛选干员')
    expect(compact).toContain('8 位')
    expect(compact.match(/class="hire"/g)).toHaveLength(6)
    expect(compact.indexOf('砾')).toBeLessThan(compact.indexOf('白面鸮'))
    expect(compact).not.toContain('干员4')
    expect(compact).not.toContain('查看全部')
    expect(compact).toContain('搜索干员')
    const { html, page } = await renderWithState({ stats }, (view) => {
      view.page.value = 1
    })
    expect(page.pages.value).toBe(2)
    expect(html.match(/class="hire"/g)).toHaveLength(2)
    expect(html).toContain('干员4')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('保底按可计算的组合统计，使用率按所选公招位的观测时长统计', async () => {
    const stats = sampleStats()
    const quality = await review(stats, 'quality')
    expect(quality).toContain('62 / 115 组')
    expect(quality).toContain('3 / 24 次')
    expect(quality).not.toContain('使用率估算')
    expect(await review(stats, 'usage')).toContain('75.00%')
    stats.filters.slot = 2
    stats.slot_usage.slots[1].observed_seconds = 22500
    stats.slot_usage.total = stats.slot_usage.slots[1]
    const usage = await review(stats, 'usage')
    expect(usage).toContain('2 号位')
    expect(usage).toContain('80.00%')
    expect(usage).toContain('招募 5小时')
    expect(usage).toContain('合计 6小时15分')
    expect(usage).not.toContain('1 号位')
    expect(usage).not.toContain('四星及以上保底率')
  })

  it('凭证明细分开显示获取区间、满潜信物与账号，触屏可直接查看计算规则', async () => {
    const stats = sampleStats()
    stats.rewards.coverage = {
      results: 72,
      exact_certificate_results: 53,
      uncertain_certificate_results: 19,
      unattributed_results: 4
    }
    const html = await ledger({ stats, account: sampleAccount() })
    expect(html).toContain('226–304')
    expect(html).toContain('686–752')
    expect(html).toContain('18 次重复获得满潜干员')
    expect(html).toContain('凭证获取规则')
    expect(html).toContain('53 条能确定凭证数量')
    expect(html).toContain('4 条招募结果未绑定账号')
    expect(html).toContain('第 2–6 次')
    expect(html).toContain('第 7 次起')
    expect(html).toMatch(
      /aria-label="6星"[^>]*>.*?<\/th>.*?黄票 ×1<\/td>.*?黄票 ×10<\/td>.*?黄票 ×15<\/td>.*?黄票 ×10<\/td>/s
    )
    expect(html).toContain('/depot/')
    expect(html).not.toContain('支援机械潜能')
    expect(html).toContain('绑定账号')
    expect(html).toContain('示例账号 · 渠道 1')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('按全部招募结果计算每个星级的占比，包含未知星级，零次不绘制占比', async () => {
    const stats = sampleStats()
    stats.summary.results = 100
    const html = await render({ stats })
    const segments = html.split('class="haul__filters"')[1].split('</div>')[0]
    const widths = Array.from(segments.matchAll(/width:([0-9.]+)%/g), (m) => Number(m[1]))
    expect(widths).toEqual([22, 15, 23, 10, 2])
    expect(widths.reduce((a, b) => a + b, 0)).toBe(72)
    stats.summary.stars = [{ stars: 6, count: 100, rate: 1 }]
    expect(await render({ stats })).toContain('width:100%')
  })

  it('有标签但没有招募结果时不展示空的星级筛选器', async () => {
    const stats = emptyStatistics()
    stats.summary.tag_groups = 2
    const html = await render({ stats })
    expect(html).toContain('所选范围内暂无招募结果')
    expect(html).not.toContain('haul__share')
    expect(html).not.toContain('按星级筛选干员')
  })

  it('星级筛选可切换和撤回，清除筛选会同时清空姓名搜索', async () => {
    const { html, page } = await renderWithState({ stats: sampleStats() }, (view) => view.choose(5))
    expect(html).toContain('白面鸮')
    expect(html.match(/class="hire"/g)).toHaveLength(1)
    expect(html).toContain('清除筛选')
    page.choose(5)
    expect(page.selected.value).toBeNull()
    page.search.value = '  砾 '
    expect(page.matches.value.map((op) => op.name)).toEqual(['砾'])
    page.reset()
    expect(page.search.value).toBe('')
    page.sort.value = 'stars'
    expect(page.visible.value.map((op) => op.name)).toEqual(['能天使', '白面鸮', '砾'])
  })

  it('从当日记录打开排名之外的干员时仍显示单份详情', async () => {
    const stats = sampleStats()
    stats.operators.push(
      ...Array.from({ length: 5 }, (_, i) => ({ name: '干员' + i, stars: 3, count: 1 }))
    )
    for (const operator of [stats.operators.at(-1), stats.operators[0]]) {
      const html = await render({ stats, operator })
      expect(html.match(/class="profile rc-reveal"/g)).toHaveLength(1)
      expect(html).toContain(operator.name)
      expect(html).toContain('查看相关记录')
    }
  })

  it('从当日记录点开干员置顶所选事件，相同事件不重复，未绑定时保留时间和账号入口', async () => {
    const stats = sampleStats()
    const selected = stats.rewards.details[0]
    const same = await render({ stats, operator: selected })
    expect(same).toContain('所选记录')
    expect(same.match(/预计获得/g)).toHaveLength(1)
    const earlier = {
      ...stats.operators[0],
      event_id: 'earlier',
      occurred_at: selected.occurred_at - 3 * 86400,
      slot: 4
    }
    const other = await render({ stats, operator: earlier })
    expect(other.match(/<time\b/g)).toHaveLength(2)
    expect(other.indexOf('所选记录')).toBeLessThan(other.indexOf('预计获得'))
    stats.rewards = null
    const unbound = await render({ stats, operator: earlier })
    expect(unbound.match(/<time\b/g)).toHaveLength(1)
    expect(unbound).toContain('查看凭证估算与账号设置')
    expect(unbound).not.toContain('预计获得')
  })

  it('干员记录按次区分招募所得与信物可兑换凭证，不把未知当成零', async () => {
    const stats = sampleStats()
    const [four, six] = stats.rewards.details
    const unavailable = await render({ stats, operator: four })
    expect(unavailable).not.toContain('信物可兑换')
    Object.assign(four, { token_yellow: 1, token_green: 0 })
    Object.assign(six, { token_yellow: 10, token_green: 0 })
    const first = await render({ stats, operator: four })
    expect(first).toContain('信物可兑换')
    expect(first).toContain('高级凭证 1 张')
    expect(first).toContain('资质凭证 30 张')
    expect(first).not.toContain('高级凭证 10 张')
    Object.assign(four, { token_yellow: 0, token_green: 5 })
    const green = await render({ stats, operator: four })
    expect(green).toContain('资质凭证 5 张')
    expect(green).toContain('资质凭证 30 张')
    expect(green).not.toContain('资质凭证 35 张')
  })

  it('凭证摘要和信物分列，展开前收起账号和计算规则', async () => {
    const stats = sampleStats()
    const html = await ledger({ stats, expanded: false })
    expect(html).toContain('226–304')
    expect(html).toMatch(/alt="高级凭证"[^>]*>\s*66/)
    expect(html).toContain('alt="资质凭证"')
    expect(html).not.toContain('张黄票 ·')
    expect(html).not.toContain('查看明细')
    expect(html).not.toContain('解除绑定')
    expect(html).not.toContain('凭证获取规则')
    stats.rewards.certificates.green = null
    expect(await ledger({ stats })).toContain('未记录')
    stats.rewards = null
    const unbound = await ledger({ stats })
    expect(unbound).toContain('绑定森空岛账号后')
    expect(unbound).not.toContain('0 张黄票')
    const missing = emptyStatistics()
    expect(await review(missing, 'quality')).toContain('暂无可供比较的记录')
    expect(await review(missing, 'drops')).toContain('暂无可与所选标签对照的招募结果')
  })

  it('单个账号需要点击绑定，多个账号必须先选择，解除需要再次确认', async () => {
    const account = sampleAccount()
    const single = await renderWithState({ account }, () => {}, RecruitAccount)
    expect(single.emit).not.toHaveBeenCalled()
    single.page.bind()
    expect(single.emit).toHaveBeenCalledWith('bind-account', ACCOUNT_KEY)
    const accounts = [...account.accounts, { account_key: 'other', label: '另一个账号' }]
    const multi = await renderWithState({ account: { accounts } }, () => {}, RecruitAccount)
    multi.page.bind()
    expect(multi.emit).not.toHaveBeenCalled()
    multi.page.selected.value = 'other'
    multi.page.bind()
    expect(multi.emit).toHaveBeenCalledWith('bind-account', 'other')
    const bound = await renderWithState(
      { account: { ...account, binding: account.accounts[0] } },
      () => {},
      RecruitAccount
    )
    expect(bound.html).toContain('已绑定')
    expect(bound.html).toContain('解除绑定')
    bound.page.unbind()
    expect(bound.emit).not.toHaveBeenCalled()
    bound.page.confirming.value = true
    bound.page.unbind()
    bound.page.unbind()
    expect(bound.emit).toHaveBeenCalledOnce()
    expect(bound.emit).toHaveBeenCalledWith('clear-account')
  })

  it('账号读取和保存错误有反馈，保存时不能再次操作', async () => {
    const account = sampleAccount()
    const pending = await renderWithState({ account, loading: true }, () => {}, RecruitAccount)
    expect(pending.html).toContain('绑定中')
    pending.page.bind()
    expect(pending.emit).not.toHaveBeenCalled()
    const html = await ledger({
      stats: sampleStats(),
      account,
      accountError: '绑定账号失败，请重试。'
    })
    expect(html).toContain('role="alert"')
    expect(html).toContain('绑定账号失败，请重试。')
  })
})
