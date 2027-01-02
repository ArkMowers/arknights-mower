import { renderToString } from '@vue/server-renderer'
import { createSSRApp, defineComponent, h, reactive, toRefs } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import axios from 'axios'
import MaaStageInventory from './MaaStageInventory.vue'
import { WEEKDAYS } from '@/utils/maa_weekly_plan'

const state = vi.hoisted(() => ({ config: null }))
vi.mock('axios', () => ({ default: { get: vi.fn() } }))
vi.mock('@/stores/config', () => ({ useConfigStore: () => state.config }))
vi.mock('@/stores/resourceVersion', () => ({
  useResourceVersionStore: () => ({ info: { current_version: 'test' } })
}))
vi.mock('pinia', () => ({ storeToRefs: (store) => toRefs(store) }))
vi.mock('./HelpText.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('div', slots.default?.())
  )
}))
vi.mock('naive-ui', () => {
  const wrapper = defineComponent({
    inheritAttrs: false,
    props: ['title', 'description'],
    setup:
      (props, { slots }) =>
      () =>
        h('div', [
          props.title,
          props.description,
          slots.header?.(),
          slots['header-extra']?.(),
          slots.default?.()
        ])
  })
  return {
    useMessage: () => ({ success: vi.fn(), error: vi.fn() }),
    ...Object.fromEntries(
      [
        'NAlert',
        'NButton',
        'NCard',
        'NDivider',
        'NEmpty',
        'NFlex',
        'NIcon',
        'NInput',
        'NInputNumber',
        'NRadioButton',
        'NRadioGroup',
        'NSelect',
        'NSpace',
        'NSpin',
        'NSwitch',
        'NTabPane',
        'NTabs',
        'NTag',
        'NText'
      ].map((name) => [name, wrapper])
    )
  }
})

const inventory = {
  重装芯片: 32,
  医疗芯片: 22,
  重装芯片组: 22,
  医疗芯片组: 17,
  近卫芯片: 3,
  近卫芯片组: 4
}
const stages = ['PR-A-1', 'PR-A-2', 'PR-D-1', 'PR-D-2', 'AP-5']
const disabledNotice = '未启用：物品上限和比例规则均不生效，按原计划执行'
const fallbackNotice = '所有关卡均已达到库存上限，本轮按原计划顺序刷取。'

function setPlan(selected) {
  state.config.maa_weekly_plan = WEEKDAYS.map((weekday) => ({ weekday, stage: [...selected] }))
}

async function renderInventory(onChipLimitsApplied, props = {}) {
  let setup
  const component = {
    ...MaaStageInventory,
    async setup(props, context) {
      setup = MaaStageInventory.setup(props, context)
      await Promise.resolve()
      return setup
    }
  }
  const html = await renderToString(createSSRApp(component, { onChipLimitsApplied, ...props }))
  return {
    html,
    preview: html.split('今日执行预览')[1],
    execution: html.split('实际执行')[1],
    refreshInventory: setup.refreshInventory,
    applyChipLimits: setup.applyChipLimits
  }
}

beforeEach(() => {
  state.config = reactive({
    maa_stage_inventory_enable: false,
    maa_weekly_plan_active: '芯片',
    maa_weekly_plan: [],
    maa_stage_limit_rules: [
      {
        stage: 'PR-A-1',
        enabled: true,
        operator: 'and',
        items: [
          { item_id: '重装芯片', limit: 5 },
          { item_id: '医疗芯片', limit: 5 }
        ]
      },
      {
        stage: 'PR-A-2',
        enabled: true,
        operator: 'and',
        items: [
          { item_id: '重装芯片组', limit: 8 },
          { item_id: '医疗芯片组', limit: 8 }
        ]
      }
    ],
    maa_stage_ratio_rules: [
      {
        name: '近卫芯片比例',
        enabled: true,
        members: [
          { stage: 'PR-D-1', item_id: '近卫芯片', ratio: 1 },
          { stage: 'PR-D-2', item_id: '近卫芯片组', ratio: 1 }
        ]
      }
    ]
  })
  setPlan(stages)
  axios.get.mockReset().mockResolvedValue({
    data: {
      inventory,
      stages: stages.map((value) => ({ value, label: value })),
      items: Object.keys(inventory).map((value) => ({ value, id: value, label: value }))
    }
  })
})

describe('库存选关生效状态', () => {
  it('未启用规则时也向周计划提供当前掉落和刷新后的库存', async () => {
    const onStageOptions = vi.fn()
    const { refreshInventory } = await renderInventory(undefined, { onStageOptions })
    expect(onStageOptions).toHaveBeenCalledWith({
      stages: stages.map((value) => ({ value, label: value })),
      inventory
    })
    const updated = {
      stages: [{ value: 'AP-5', materials: [{ id: '4006', name: '采购凭证' }] }],
      inventory: { 4006: 0 }
    }
    axios.get
      .mockResolvedValueOnce({ data: { success: true } })
      .mockResolvedValueOnce({ data: updated })
    await refreshInventory()
    expect(onStageOptions).toHaveBeenLastCalledWith(updated)
    expect(axios.get).toHaveBeenCalledTimes(3)
  })

  it('无需悬停即可读取比例分数的计算方式和不参与原因', async () => {
    state.config.maa_stage_ratio_rules[0].members[1].ratio = 0
    const { html } = await renderInventory()
    const scores = html.match(/<span class="rule-score"[^>]*>[^<]*<\/span>/g)
    expect(scores).toHaveLength(2)
    for (const [index, text, hint] of [
      [0, '÷ 3.00', '库存 ÷ 比例'],
      [1, '不参与', '比例为 0 或没有物品时不参与']
    ]) {
      expect(scores[index]).toContain(text)
      expect(scores[index]).toContain(`data-tip="${hint}"`)
      expect(scores[index]).toContain(`aria-description="${hint}"`)
    }
  })

  it('只在一键绑定的规则上标明随过期关卡清理', async () => {
    state.config.maa_stage_ratio_rules.push({
      name: '复刻',
      enabled: true,
      activity_binding: true,
      members: []
    })
    const { html } = await renderInventory()
    expect(html.match(/>随过期关卡清理</g)).toHaveLength(1)
  })

  it('关闭总开关时按原计划执行，不显示跳过或比例选择决策', async () => {
    const plan = [...stages, 'Annihilation']
    setPlan(plan)
    const { html, preview, execution } = await renderInventory()
    expect(html).not.toContain('将跳过')
    expect(html).not.toContain('当前优先')
    expect(html).toContain(disabledNotice)
    expect(preview).not.toContain('达到上限')
    expect(preview).not.toContain('比例选择')
    expect(preview).not.toContain(fallbackNotice)
    for (const [index, stage] of plan.entries()) {
      expect(execution).toContain(stage)
      if (index > 0) {
        expect(execution.indexOf(stage)).toBeGreaterThan(execution.indexOf(plan[index - 1]))
      }
    }
    expect(axios.get).toHaveBeenCalledOnce()
  })

  it('切换总开关后显示真实跳过和比例选择，保留配置及原计划', async () => {
    const original = JSON.parse(JSON.stringify(state.config))
    await renderInventory()
    state.config.maa_stage_inventory_enable = true
    const { html, preview, execution } = await renderInventory()
    expect(html).toContain('已达上限，将跳过')
    expect(html).toContain('当前优先 PR-D-1')
    expect(preview).toContain('达到上限')
    expect(preview).toContain('比例选择')
    expect(html).not.toContain(disabledNotice)
    expect(execution).toContain('PR-D-1')
    for (const stage of ['PR-A-1', 'PR-A-2', 'PR-D-2', 'AP-5']) {
      expect(execution).not.toContain(stage)
    }
    state.config.maa_stage_inventory_enable = false
    const disabled = await renderInventory()
    for (const stage of stages) expect(disabled.execution).toContain(stage)
    expect(disabled.html).not.toContain('将跳过')
    expect(disabled.html).not.toContain('当前优先')
    expect(state.config).toEqual(original)
  })

  it.each([false, true])('全部关卡达标且总开关为 %s 时按原顺序刷取', async (enabled) => {
    state.config.maa_stage_inventory_enable = enabled
    state.config.maa_stage_ratio_rules[0].members = [
      { stage: 'PR-A-1', item_id: '重装芯片', ratio: 1 },
      { stage: 'PR-A-2', item_id: '重装芯片组', ratio: 5 }
    ]
    setPlan(['PR-A-1', 'PR-A-2'])
    const { html, preview, execution } = await renderInventory()
    expect(preview.includes(fallbackNotice)).toBe(enabled)
    expect(html).not.toContain('将跳过')
    expect(html).not.toContain('当前优先')
    expect(execution).toContain('PR-A-1')
    expect(execution.indexOf('PR-A-2')).toBeGreaterThan(execution.indexOf('PR-A-1'))
  })

  it('启用后跳过达标芯片关卡，并执行无库存规则的后备关卡', async () => {
    state.config.maa_stage_inventory_enable = true
    state.config.maa_stage_ratio_rules = []
    setPlan(['PR-A-1', 'PR-A-2', 'AP-5'])
    const { preview, execution } = await renderInventory()
    expect(preview).toContain('达到上限')
    expect(preview).not.toContain(fallbackNotice)
    expect(execution).not.toContain('PR-A-1')
    expect(execution).not.toContain('PR-A-2')
    expect(execution).toContain('AP-5')
  })

  it('单条规则关闭时明确显示未启用，并保留原计划', async () => {
    state.config.maa_stage_inventory_enable = true
    for (const rule of [
      ...state.config.maa_stage_limit_rules,
      ...state.config.maa_stage_ratio_rules
    ]) {
      rule.enabled = false
    }
    const { html, preview, execution } = await renderInventory()
    expect(html.match(/规则未启用/g)).toHaveLength(3)
    expect(html).not.toContain('将跳过')
    expect(html).not.toContain('当前优先')
    expect(preview).not.toContain('达到上限')
    expect(preview).not.toContain('比例选择')
    for (const stage of stages) expect(execution).toContain(stage)
  })

  it('今日执行预览的关卡标签与每天的关卡一样带主要掉落图标', async () => {
    const icons = { 'PR-A-1': ['重装芯片', '医疗芯片'] }
    const { preview, execution } = await renderInventory(undefined, {
      stageIcons: (stage) => icons[stage] ?? []
    })
    // 实际执行中，两种芯片的图标排在 PR-A-1 前面，其他关卡没有图标。
    const at = execution.indexOf('PR-A-1')
    for (const name of icons['PR-A-1']) {
      expect(execution.slice(0, at)).toContain(`/depot/${encodeURIComponent(name)}.webp`)
    }
    expect(execution.slice(at)).not.toContain('weekly-stage-icon')
    // 原计划和实际执行各画一次。
    expect(preview.match(/class="weekly-stage-icon"/g)).toHaveLength(4)
  })
})

describe('一键芯片上限启用库存选关', () => {
  beforeEach(() => {
    state.config.maa_weekly_plan = [{ weekday: '周一', stage: ['1-7'] }]
    state.config.maa_weekly_plan_active = '常规'
    state.config.maa_stage_limit_rules = [{ stage: '1-7', enabled: true, items: [] }]
    state.config.maa_stage_ratio_rules = [{ name: '活动比例', enabled: false, members: [] }]
    axios.get.mockResolvedValue({
      data: {
        stages: [
          {
            value: 'PR-A-1',
            materials: [
              { id: '3231', name: '重装芯片' },
              { id: '3261', name: '医疗芯片' }
            ]
          }
        ],
        items: []
      }
    })
  })

  it.each([false, true])('原开关为 %s 时应用上限后启用，重复应用保留其他规则', async (enabled) => {
    state.config.maa_stage_inventory_enable = enabled
    const otherRule = state.config.maa_stage_limit_rules[0]
    const ratios = state.config.maa_stage_ratio_rules
    const onApplied = vi.fn(() => {
      expect(state.config.maa_stage_inventory_enable).toBe(true)
    })
    const { applyChipLimits } = await renderInventory(onApplied)
    expect(state.config.maa_stage_inventory_enable).toBe(enabled)

    applyChipLimits()

    expect(state.config.maa_stage_inventory_enable).toBe(true)
    expect(state.config.maa_stage_limit_rules).toEqual([
      otherRule,
      {
        stage: 'PR-A-1',
        operator: 'and',
        enabled: true,
        items: [
          { item_id: '3231', item_name: '重装芯片', limit: 5 },
          { item_id: '3261', item_name: '医疗芯片', limit: 5 }
        ]
      }
    ])
    state.config.maa_stage_inventory_enable = false
    applyChipLimits()
    expect(state.config.maa_stage_inventory_enable).toBe(true)
    expect(state.config.maa_stage_limit_rules).toHaveLength(2)
    expect(state.config.maa_stage_limit_rules[0]).toBe(otherRule)
    expect(state.config.maa_stage_ratio_rules).toBe(ratios)
    expect(onApplied).toHaveBeenCalledTimes(2)
  })
})
