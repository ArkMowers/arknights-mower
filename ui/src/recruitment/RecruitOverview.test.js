import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import { createSSRApp, h, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import RecruitResults from './RecruitResults.vue'
import RecruitManualPanel from './RecruitManualPanel.vue'
import RecruitOverview from './RecruitOverview.vue'
import { manualDraftsKey } from './manual'
import { emptyOverview } from './overview'
import { emptyStatistics } from './statistics'

const clean = (html) => html.replace(/ data-v-\w+/g, '')

const render = (props = {}) =>
  renderToString(createSSRApp({ render: () => h(RecruitOverview, props) }))

function sampleStats() {
  const stats = emptyStatistics()
  stats.generated_at = 1793244633
  stats.coverage = { ...stats.coverage, event_count: 900, complete_tag_groups: 240 }
  stats.summary = {
    ...stats.summary,
    starts: 62,
    results: 72,
    top: 25,
    senior: 20,
    tag_groups: 115
  }
  stats.rewards = {
    account_bound: true,
    certificates: {
      yellow: { min: 226, max: 304 },
      green: { min: 686, max: 752 }
    }
  }
  stats.operators = [
    { char_id: 'char_1', name: '砾', stars: 4, count: 14 },
    { char_id: 'char_2', name: '能天使', stars: 6, count: 12 },
    { char_id: 'char_3', name: '白面鸮', stars: 5, count: 12 },
    { char_id: 'char_4', name: 'Lancet-2', stars: 1, count: 12 },
    { char_id: 'char_5', name: '炎熔', stars: 3, count: 10 },
    { char_id: 'char_6', name: '古米', stars: 4, count: 9 },
    { char_id: 'char_7', name: '德克萨斯', stars: 5, count: 6 },
    { char_id: 'char_8', name: '塞雷娅', stars: 6, count: 4 },
    { char_id: 'char_9', name: '第九位', stars: 6, count: 1 }
  ]
  return stats
}

function sampleItem(overrides = {}) {
  const candidates = [
    { char_id: 'op_1', name: '能天使', stars: 6 },
    { char_id: 'op_2', name: '银灰', stars: 6 }
  ]
  return {
    id: 7,
    slot: 2,
    status: 'awaiting_choice',
    reason: 'manual_rare_tag',
    tag_group_id: 'group-one',
    tags: ['输出', '生存', '近战位', '远程位', '治疗'],
    observed_at: 1793102000,
    expected_star: null,
    selected_tags: null,
    duration_minutes: null,
    combinations: [
      { tags: ['输出'], stars: 6, candidates },
      { tags: ['输出', '生存'], stars: 5, candidates: [candidates[0]] },
      { tags: ['生存'], stars: 4, candidates: [candidates[1]] }
    ],
    recommended: { tags: ['输出'], stars: 6, candidates },
    status_detail: null,
    created_at: 1793102000,
    updated_at: 1793102000,
    ...overrides
  }
}

function queuedItem(overrides = {}) {
  return sampleItem({
    id: 8,
    slot: 3,
    status: 'queued',
    selected_tags: ['输出'],
    expected_star: 6,
    duration_minutes: 540,
    ...overrides
  })
}

function sampleManual(items = []) {
  return { generated_at: 1793102400, items }
}

describe('公招总览', () => {
  it('公招位明细显示四个公招位与支援机械潜能，办公室留在主面板', async () => {
    const overview = emptyOverview()
    overview.base = {
      ...overview.base,
      pool_roster: {
        char_285_medic2: { owned: true, potential: 6 },
        char_4136_phonor: { owned: false, potential: null }
      }
    }
    const html = clean(await render({ overview, stats: sampleStats(), manual: sampleManual() }))
    expect(html).toContain('公招位</h2>')
    const order = ['id="recruit-slots-heading"', 'id="recruit-robots-heading"'].map((id) =>
      html.indexOf(id)
    )
    expect(order.every((position) => position > -1)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
    expect(html).not.toContain('招募结果')
    expect(html).not.toContain('人力办公室</h2>')
    expect(html).toContain('支援机械潜能</h2>')
    expect(html).toContain('Lancet-2')
    expect(html).toContain('PhonoR-0')
    const phonor = html.split('</li>').find((row) => row.includes('robots__name">PhonoR-0'))
    expect(phonor).toMatch(/data-tip="未持有"[^>]*>NEW<\/span>/)
    const lancet = html.split('</li>').find((row) => row.includes('robots__name">Lancet-2'))
    expect(lancet).toMatch(/class="potential"[^>]*alt="满潜"/)
    expect(phonor).not.toContain('class="potential"')
    expect(lancet).not.toContain('NEW')
    expect(html).toContain('CONFESS-47')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('待选与已排队的公招位分别标记动作，操作表单在独立明细打开', async () => {
    const active = clean(
      await render({
        overview: emptyOverview(),
        stats: sampleStats(),
        manual: sampleManual([sampleItem(), queuedItem()])
      })
    )
    expect(active).toContain('选择标签')
    expect(active).not.toContain('确认招募')
    expect(active).toContain('等待执行')

    const idle = clean(await render({ stats: sampleStats(), manual: sampleManual() }))
    expect(idle).not.toContain('等待执行')
  })

  it('公招位首次读取显示骨架，招募结果独立展示当前范围内前六名干员', async () => {
    const first = await render({ overviewLoading: true })
    expect(first).toContain('正在读取公招位')
    expect(first).not.toContain('暂无记录')
    const app = createSSRApp({ render: () => h(RecruitResults, { stats: sampleStats() }) })
    setupCssRenderSsr(app)
    const ranking = await renderToString(app)
    expect(ranking).toContain('招募结果')
    expect(ranking).toContain('按星级筛选干员')
    expect(ranking.indexOf('砾')).toBeLessThan(ranking.indexOf('能天使'))
    expect(ranking.indexOf('能天使')).toBeLessThan(ranking.indexOf('白面鸮'))
    expect(ranking.replace(/<[^>]*>/g, '')).toContain('14 次')
    expect(ranking).toContain('古米')
    expect(ranking).not.toContain('德克萨斯')
    expect(ranking).not.toContain('凭证估算')
  })

  it('统计为空或缺省时不伪造零，显示破折号与引导说明', async () => {
    const stats = emptyStatistics()
    stats.generated_at = 1793244633
    const html = clean(await render({ overview: emptyOverview(), stats, manual: sampleManual() }))
    expect(html).toContain('支援机械潜能')
    expect(html).not.toContain('0 位满潜')
    expect(html).not.toMatch(/undefined|NaN/)
  })
})

function renderInteractive(props, drafts) {
  const events = { choose: [], cancel: [] }
  const instances = {}
  const app = createSSRApp({
    render: () =>
      h(RecruitManualPanel, {
        items: props.manual.items,
        onChoose: (payload) => events.choose.push(payload),
        onCancel: (id) => events.cancel.push(id)
      })
  })
  if (drafts) app.provide(manualDraftsKey, drafts)
  app.mixin({
    beforeCreate() {
      const name = this.$options.__name || this.$options.name
      if (name) instances[name] = this
    }
  })
  return { app, events, instances, html: renderToString(app) }
}

describe('公招手动选择', () => {
  it('离开手动选择再回来时恢复原待办的未提交标签，同一公招位的新待办仍用自己的推荐组合', async () => {
    const drafts = reactive({})
    const item = sampleItem()
    const original = renderInteractive({ manual: sampleManual([item]) }, drafts)
    await original.html
    original.instances.RecruitManualPanel.$.setupState.toggleTag(item, '生存')
    const restored = renderInteractive({ manual: sampleManual([item]) }, drafts)
    expect(await restored.html).toMatch(/manual__review[^]*?输出[^]*?生存/)
    restored.instances.RecruitManualPanel.$.setupState.submit(item)
    expect(restored.events.choose).toEqual([{ id: 7, tags: ['输出', '生存'] }])
    const replacement = renderInteractive(
      { manual: sampleManual([sampleItem({ id: 12 })]) },
      drafts
    )
    await replacement.html
    expect(replacement.instances.RecruitManualPanel.$.setupState.selectedOf({ id: 12 })).toEqual([
      '输出'
    ])
  })

  it('选择标签、提交与跳过分别发出 choose 和 cancel', async () => {
    const item = sampleItem()
    const { instances, events, html } = renderInteractive({ manual: sampleManual([item]) })
    await html
    const manual = instances.RecruitManualPanel.$.setupState
    manual.toggleTag(item, '生存')
    manual.submit(item)
    expect(events.choose).toEqual([{ id: 7, tags: ['输出', '生存'] }])
    manual.cancel(item)
    expect(events.cancel).toEqual([7])
  })
})
