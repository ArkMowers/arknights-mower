import { renderToString } from '@vue/server-renderer'
import {
  createSSRApp,
  createRenderer,
  defineComponent,
  getCurrentInstance,
  h,
  nextTick,
  reactive,
  ref,
  ssrContextKey
} from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MaaWeekly from './MaaWeekly.vue'
import axios from 'axios'
import { CHIP_STAGES, WEEKDAYS } from '@/utils/maa_weekly_plan'

const state = vi.hoisted(() => ({
  config: {},
  store: null,
  resource: null,
  editor: null,
  planSelectors: null,
  tableProps: null,
  showInventory: null,
  applyChips: null,
  showTable: null
}))
vi.mock('@/stores/resourceVersion', () => ({ useResourceVersionStore: () => state.resource }))
vi.mock('@/stores/config', () => ({ useConfigStore: () => state.store }))
vi.mock('pinia', () => ({ storeToRefs: () => state.config }))
vi.mock('axios', () => ({ default: { get: vi.fn(async () => ({ data: [] })) } }))
vi.mock('./WeeklyPlanSelector.vue', async (original) => {
  const { default: component } = await original()
  return {
    default: {
      ...component,
      setup(props, context) {
        const bindings = component.setup(props, context)
        state.planSelectors[props.part] = bindings
        return bindings
      }
    }
  }
})
vi.mock('./HelpText.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('div', slots.default?.())
  )
}))
vi.mock('@/configuration/TaskPanel.vue', () => ({
  default: defineComponent({
    props: ['task'],
    setup:
      (props, { slots }) =>
      () =>
        h('section', { 'data-task-panel': props.task }, [
          h('header', [slots['title-extra']?.(), slots.actions?.()]),
          slots.default?.()
        ])
  })
}))
vi.mock('./MowerInputNumber.vue', () => ({ default: defineComponent(() => () => h('div')) }))
vi.mock('./MaaStageInventory.vue', () => ({
  default: defineComponent({
    emits: ['chip-limits-applied', 'stage-options'],
    setup(_, { emit }) {
      let parent = getCurrentInstance().parent
      while (parent && !parent.type.__file?.endsWith('/MaaWeekly.vue')) parent = parent.parent
      state.editor = parent
      state.showInventory = (data) => emit('stage-options', data)
      state.applyChips = () => emit('chip-limits-applied')
      return () => h('button', { onClick: state.applyChips }, '一键芯片上限')
    }
  })
}))
vi.mock('./MaaWeeklyTable.vue', () => ({
  default: defineComponent({
    props: ['stageOrder'],
    setup(props) {
      state.tableProps = props
      return () => h('div')
    }
  })
}))
vi.mock('naive-ui', () => {
  const wrapper = defineComponent({
    setup:
      (_, { slots }) =>
      () =>
        h('div', slots.default?.())
  })
  return {
    ...Object.fromEntries(
      [
        'NA',
        'NButton',
        'NButtonGroup',
        'NCard',
        'NCheckbox',
        'NCheckboxGroup',
        'NDatePicker',
        'NFlex',
        'NForm',
        'NFormItem',
        'NIcon',
        'NInput',
        'NModal',
        'NRadio',
        'NRadioGroup',
        'NSelect',
        'NSpace',
        'NSwitch',
        'NTab',
        'NTabs',
        'NTag'
      ].map((name) => [name, wrapper])
    ),
    NCard: defineComponent(
      (_, { slots }) =>
        () =>
          h('section', [h('header', slots.header?.()), slots.default?.()])
    ),
    NTabPane: defineComponent({
      props: ['name'],
      setup:
        (props, { slots }) =>
        () =>
          h('div', props.name === 'table' && !state.showTable.value ? [] : slots.default?.())
    })
  }
})

describe('周计划芯片按钮排序联动', () => {
  let storage
  beforeEach(() => {
    storage = new Map([
      [
        'maa-weekly-plan-table-stage-order',
        JSON.stringify(['CE-6', 'PR-D-2', '1-7', 'Annihilation'])
      ]
    ])
    vi.stubGlobal('window', {
      localStorage: {
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => storage.set(key, value)
      }
    })
    state.resource = reactive({ info: { current_version: 'old' } })
    state.store = {
      update_weekly_plan_active: vi.fn(),
      delete_weekly_plan: vi.fn(),
      update_weekly_plan_activity_fallback: vi.fn(),
      refresh_weekly_plan_metadata: vi.fn()
    }
    state.planSelectors = {}
    axios.get.mockReset().mockResolvedValue({ data: [] })
    state.showTable = ref(false)
    state.tableProps = null
    state.config = Object.fromEntries(
      [
        'stage_plan_enable',
        'stage_plan_runner',
        'medicine_expire_days',
        'medicine_use_all_date',
        'maa_report_to_penguin',
        'maa_report_to_yituliu',
        'maa_yituliu_id',
        'maa_penguin_id',
        'ap_fallback',
        'maa_weekly_plan_active'
      ].map((key) => [key, ref('')])
    )
    state.config.event_rerun = ref({ enabled: false, use_sanity_potion: true })
    state.config.maa_weekly_plan_options = ref([])
    state.config.maa_weekly_plan_activity_fallbacks = ref({})
    state.config.maa_weekly_plan_activity_switch_times = ref({})
    state.config.maa_weekly_plan_activity_end_times = ref({})
    state.config.maa_event_shop = ref({})
    state.config.filterStageByAvailability = ref(true)
    state.config.maa_weekly_plan = ref([
      { weekday: '周一', stage: ['1-7', 'PR-B-2', 'Annihilation', 'PR-D-2'], medicine: 2 },
      { weekday: '周二', stage: ['1-7', 'PR-D-2', 'CE-6'], sanity_threshold: 50 }
    ])
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function mountEditor() {
    const node = () => ({ children: [], parent: null })
    const renderer = createRenderer({
      createElement: node,
      createText: node,
      createComment: node,
      setText() {},
      setElementText() {},
      patchProp() {},
      parentNode: (child) => child.parent,
      nextSibling: () => null,
      insert(child, parent) {
        child.parent = parent
        parent.children.push(child)
      },
      remove(child) {
        if (child.parent)
          child.parent.children = child.parent.children.filter((item) => item !== child)
      }
    })
    const app = renderer.createApp({ ...MaaWeekly, render: () => h('div') })
    app.provide(ssrContextKey, { modules: new Set() })
    app.provide('mobile', false)
    app.mount(node())
    state.editor = app._instance
    return app
  }

  it('自上而下排列方案、每天的关卡和各组设置，启用开关由任务详情统一提供', async () => {
    state.config.stage_plan_runner.value = 'maa'
    const app = createSSRApp(MaaWeekly)
    app.provide('mobile', false)
    const html = await renderToString(app)
    const table = html.indexOf('weekly-plan-table')
    expect(html).not.toContain('data-task-panel=')
    expect(html).not.toContain('刷理智周计划')
    expect(html).not.toContain('aria-label="启用周计划"')
    expect(html.indexOf('支持 MAA 支持的所有关卡')).toBeLessThan(table)
    expect(html).toContain('PRTS.wiki 关卡一览')
    expect(html).toContain('href="https://m.prts.wiki/')
    // 不再分页签，有关联的设置相邻：执行方式紧跟着 MAA 的掉落上报，再是间隔；当前方案与活动结束后
    // 的切换在同一组；理智药紧接每天的关卡；内容最长的库存选关在最后，不把其他各组压到下面。
    expect(html).not.toContain('aria-label="刷理智设置"')
    expect(html).toContain('优先刷复刻SS活动普通战斗关')
    expect(html).toContain('用完理智药的日期')
    expect(html).toContain('不受每天的每次吃药限制')
    expect(html).toContain('value-format="yyyy-MM-dd"')
    expect(html).toContain('consistent-menu-width="false"')
    expect(html.indexOf('每天的关卡')).toBeLessThan(table)
    // 没有选关卡的日期提示选择关卡。
    expect(html).toContain('placeholder="选择关卡"')
    expect(html).not.toContain('不刷')
    const titles = [...html.matchAll(/class="task-fields-title"[^>]*>([^<]+)</g)].map(
      (match) => match[1]
    )
    expect(titles).toEqual(['执行', '方案', '理智药', '复刻活动'])
    expect(html).not.toContain('>掉落上报<')
    const order = [
      '>执行方式<',
      '>上报至企鹅物流<',
      '>上报至一图流<',
      '>日常任务间隔<',
      '>当前方案<',
      '>活动结束后切换到<',
      'weekly-plan-table',
      '>理智药<',
      '>复刻活动<',
      '>库存选关</h4>'
    ].map((text) => html.indexOf(text))
    expect(order.every((position) => position >= 0)).toBe(true)
    expect(order).toEqual([...order].sort((a, b) => a - b))
    // 随方案保存的每天的关卡和库存选关在标题旁写出当前方案名，共用的各组没有；当前方案一行写明
    // 哪些设置随方案保存。
    expect(html).toContain('每天的关卡、库存选关与活动结束后的切换随方案保存')
    expect(html.match(/class="weekly-plan-tag"/g)).toHaveLength(2)
    const shared = html.slice(html.indexOf('>理智药<'), html.indexOf('>库存选关</h4>'))
    expect(shared).not.toContain('weekly-plan-tag')
    // 今天所在的一行用绿色标出，不再用表示错误的红色。
    expect(html).not.toContain('mower-error')
  })

  it('Mower 执行时，关卡体力默认值紧跟执行方式，没有掉落上报', async () => {
    state.config.stage_plan_runner.value = 'mower'
    const app = createSSRApp(MaaWeekly)
    app.provide('mobile', false)
    const html = await renderToString(app)
    const runner = html.indexOf('>执行方式<')
    const fallback = html.indexOf('>关卡体力默认值<')
    expect(runner).toBeGreaterThan(-1)
    expect(fallback).toBeGreaterThan(runner)
    expect(fallback).toBeLessThan(html.indexOf('>日常任务间隔<'))
    expect(html).not.toContain('上报至企鹅物流')
    expect(html).not.toContain('上报至一图流')
    expect(html).toContain('不受每天的体力阈值限制')
  })

  it('游戏日刷新后清空过期日期的显示并保留以后日期', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-25T03:59:59+08:00'))
    state.config.medicine_use_all_date.value = '2026-11-24'
    const app = mountEditor()
    try {
      expect(state.editor.setupState.scheduledMedicineDate).toBe('2026-11-24')
      await vi.advanceTimersByTimeAsync(1000)
      expect(state.editor.setupState.scheduledMedicineDate).toBeNull()
      expect(state.config.medicine_use_all_date.value).toBe('2026-11-24')

      state.editor.setupState.scheduledMedicineDate = '2026-11-26'
      expect(state.editor.setupState.scheduledMedicineDate).toBe('2026-11-26')
      expect(state.config.medicine_use_all_date.value).toBe('2026-11-26')
    } finally {
      app.unmount()
      vi.useRealTimers()
    }
  })

  it('保存切换目标时阻止切换方案，之后按新方案的目标保存切换时间', async () => {
    const active = state.config.maa_weekly_plan_active
    const fallbacks = state.config.maa_weekly_plan_activity_fallbacks
    active.value = '活动 A'
    state.config.maa_weekly_plan_options.value = ['活动 A', '活动 B', '常规 A', '常规 B']
    fallbacks.value = { '活动 B': '常规 B' }
    let finishFallback
    state.store.update_weekly_plan_activity_fallback.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishFallback = () => {
            fallbacks.value = { ...fallbacks.value, '活动 A': '常规 A' }
            resolve()
          }
        })
    )
    state.store.update_weekly_plan_active.mockImplementation(async (name) => (active.value = name))
    const app = createSSRApp(MaaWeekly)
    app.provide('mobile', false)
    await renderToString(app)
    const { plan, fallback } = state.planSelectors

    const savingFallback = fallback.handleFallback('常规 A')
    await plan.handleSelect('活动 B')
    expect(state.store.update_weekly_plan_active).not.toHaveBeenCalled()
    expect(active.value).toBe('活动 A')
    finishFallback()
    await savingFallback

    await plan.handleSelect('活动 B')
    expect(active.value).toBe('活动 B')
    expect(fallback.fallbackValue.value).toBe('常规 B')
    await fallback.handleFallbackTime(123000)
    expect(state.store.update_weekly_plan_activity_fallback.mock.calls).toEqual([
      ['常规 A'],
      ['常规 B', 123]
    ])
  })

  it('下拉选项和标签提示随库存刷新，已选标签、关卡代号和计划保持不变', async () => {
    state.config.stage_plan_runner.value = 'maa'
    const selected = JSON.stringify(state.config.maa_weekly_plan.value)
    const app = createSSRApp(MaaWeekly)
    app.provide('mobile', false)
    await renderToString(app)
    const editor = state.editor.setupState
    const stages = [
      { value: 'CE-6', materials: [{ id: '4001', name: '龙门币' }] },
      { value: 'AP-5', materials: [{ id: '4006', name: '采购凭证' }] },
      {
        value: 'PR-A-1',
        materials: [
          { id: 3231, name: '重装芯片' },
          { id: '3261', name: '医疗芯片' }
        ]
      }
    ]
    const option = (value) => editor.stageOptions.find((item) => item.value === value)
    async function menu(value) {
      const html = await renderToString(editor.renderStageOption(option(value)))
      return html.replace(/\s+/g, ' ')
    }
    expect(await menu('CE-6')).not.toContain('库存')
    state.showInventory({ stages, inventory: { 4001: 12345678, 4003: 320, 4006: 0, 3231: 6 } })
    expect(await menu('CE-6')).toContain('龙门币 (CE)')
    expect(await menu('CE-6')).toContain('库存：12,345,678')
    expect(await menu('Annihilation')).toContain('库存：320')
    expect(await menu('AP-5')).toContain('库存：0')
    expect(await menu('PR-A-1')).toContain('库存：重装 6 医疗 —')
    expect(await menu('')).not.toContain('库存')
    state.showInventory({ stages, inventory: { 3231: 3, 3261: 12 } })
    expect(await menu('CE-6')).not.toContain('库存')
    expect(await menu('PR-A-1')).toContain('库存：重装 3 医疗 12')
    const tag = editor.renderStageTag(state.config.maa_weekly_plan.value[0])({
      option: option('PR-A-1')
    })
    expect(tag.props['data-tip'].replace(/\s+/g, ' ')).toBe('库存：重装 3 医疗 12')
    const tagHtml = await renderToString(tag)
    expect(tagHtml.match(/weekly-stage-icon/g)).toHaveLength(2)
    expect(tagHtml).toContain('医疗重装1')
    expect(tagHtml.replace(/<[^>]+>/g, '')).not.toContain('库存')
    expect(JSON.stringify(state.config.maa_weekly_plan.value)).toBe(selected)
  })

  it('搓玉提示只标注开放且效率为正的活动关，保留库存和计划', async () => {
    const selected = JSON.stringify(state.config.maa_weekly_plan.value)
    const options = [
      {
        value: 'UR-5',
        label: 'UR-5:固源岩(库存:12)',
        materials: [{ id: '30012', name: '固源岩' }]
      },
      { value: 'UR-6', label: 'UR-6' },
      { value: 'XS-5', label: 'XS-5（预载）', preloaded: true }
    ]
    axios.get.mockResolvedValueOnce({ data: options }).mockResolvedValueOnce({
      data: { 'UR-5': 0.7, 'UR-6': -1, 'XS-5': 1 }
    })
    const app = mountEditor()
    const editor = state.editor.setupState
    await vi.waitFor(() =>
      expect(editor.latestActivityOptions[0]?.efficiencyHint).toBe('搓玉 0.7 玉/理智')
    )
    expect(axios.get.mock.calls[1][0]).toMatch(/\/stage\/orundum-efficiency$/)
    const [stage, ...rest] = editor.latestActivityOptions
    expect(rest).toEqual(options.slice(1))
    const regular = editor.stageOptions.find((option) => option.value === '1-7')
    const stages = [{ ...regular, materials: stage.materials }]
    for (const count of [undefined, 45, 0]) {
      editor.inventoryData = { stages, inventory: { 30012: count } }
      const stock = `库存：${count ?? 12}`
      const label = await renderToString(editor.renderStageOption(stage))
      expect(label).toContain('UR-5:固源岩</span>')
      expect(label).toContain(`class="weekly-stage-stock">${stock}</span>`)
      expect(label.match(/库存/g)).toHaveLength(1)
      expect(label).toContain(stage.efficiencyHint)
      const tag = editor.renderStageTag(state.config.maa_weekly_plan.value[0])({ option: stage })
      expect(tag.props['data-tip']).toBe(`${stock} · 搓玉 0.7 玉/理智`)
      const other = await renderToString(editor.renderStageOption(regular))
      if (count === undefined) expect(other).not.toContain('库存')
      else expect(other).toContain(stock)
    }
    expect(JSON.stringify(state.config.maa_weekly_plan.value)).toBe(selected)
    app.unmount()
  })

  it('效率请求不阻塞活动关，失败或过期时保留最新选项', async () => {
    let finish
    const options = [{ value: 'UR-5', materials: [{ id: '30012' }] }]
    axios.get.mockResolvedValueOnce({ data: options }).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve
        })
    )
    const app = mountEditor()
    const editor = state.editor.setupState
    await vi.waitFor(() => expect(editor.activityLoading).toBe(false))
    expect(editor.latestActivityOptions).toEqual(options)
    const fresh = [{ ...options[0], label: 'UR-5:固源岩(库存:2)' }]
    axios.get.mockResolvedValueOnce({ data: fresh }).mockRejectedValueOnce(new Error('offline'))
    await editor.loadLatestActivityStages()
    finish({ data: { 'UR-5': 0.9 } })
    await nextTick()
    expect(editor.latestActivityOptions).toEqual(fresh)
    expect(editor.activityError).toBe('')
    app.unmount()
  })

  it('资源变更后重读活动并保留周计划选择', async () => {
    const selected = JSON.stringify(state.config.maa_weekly_plan.value)
    const app = mountEditor()
    await vi.waitFor(() => expect(state.editor.setupState.activityLoading).toBe(false))
    expect(state.editor.setupState.latestActivityOptions).toEqual([])
    const options = [{ value: 'YW-8', code: 'YW-8', label: 'YW-8' }]
    axios.get.mockResolvedValue({ data: options })
    state.resource.info.current_version = 'new'
    await vi.waitFor(() => expect(state.editor.setupState.latestActivityOptions).toEqual(options))
    expect(axios.get).toHaveBeenCalledTimes(2)
    expect(JSON.stringify(state.config.maa_weekly_plan.value)).toBe(selected)
    app.unmount()
  })

  it('重试成功清除活动读取错误，旧请求不能覆盖新资源', async () => {
    axios.get.mockRejectedValueOnce(new Error('offline'))
    const app = mountEditor()
    await vi.waitFor(() => expect(state.editor.setupState.activityError).toContain('读取失败'))
    let finishOld
    axios.get.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishOld = resolve
        })
    )
    const oldRequest = state.editor.setupState.loadLatestActivityStages()
    const options = [{ value: 'YW-8' }]
    axios.get.mockResolvedValue({ data: options })
    state.resource.info.current_version = 'new'
    await vi.waitFor(() => expect(state.editor.setupState.latestActivityOptions).toEqual(options))
    finishOld({ data: [] })
    await oldRequest
    await nextTick()
    expect(state.editor.setupState.latestActivityOptions).toEqual(options)
    expect(state.editor.setupState.activityError).toBe('')
    app.unmount()
  })

  it('表格未挂载时按钮仍更新共享排序和每日执行顺序', async () => {
    const app = createSSRApp(MaaWeekly)
    app.provide('mobile', false)
    app.component(
      'mower-input-number',
      defineComponent(() => () => h('div'))
    )
    const html = await renderToString(app)
    expect(html).toContain('使用临期理智药')
    expect(html).not.toContain('只在周末')
    expect(state.tableProps).toBeNull()
    state.applyChips()
    expect(state.editor.setupState.tableStageOrder).toEqual([
      'Annihilation',
      ...CHIP_STAGES,
      'CE-6',
      '1-7'
    ])
    expect(state.config.maa_weekly_plan.value).toEqual([
      {
        weekday: '周一',
        stage: ['Annihilation', 'PR-A-1', 'PR-A-2', 'PR-B-1', 'PR-B-2', 'PR-D-2', '1-7'],
        medicine: 2
      },
      {
        weekday: '周二',
        stage: ['PR-B-1', 'PR-B-2', 'PR-D-1', 'PR-D-2', 'CE-6', '1-7'],
        sanity_threshold: 50
      }
    ])
    const selected = JSON.stringify(state.config.maa_weekly_plan.value)
    state.applyChips()
    expect(JSON.stringify(state.config.maa_weekly_plan.value)).toBe(selected)
  })

  it.each([true, false])('开放日过滤为 %s 时一键勾选全部芯片关卡', async (filterEnabled) => {
    state.config.maa_weekly_plan.value = WEEKDAYS.map((weekday) => ({ weekday, stage: ['1-7'] }))
    const app = createSSRApp(MaaWeekly)
    app.provide('mobile', false)
    await renderToString(app)
    state.editor.setupState.filterStageByAvailability = filterEnabled
    state.applyChips()
    const openFamilies = [
      ['A', 'B'],
      ['B', 'D'],
      ['C', 'D'],
      ['A', 'C'],
      ['A', 'B'],
      ['B', 'C', 'D'],
      ['A', 'C', 'D']
    ]
    for (const [index, plan] of state.config.maa_weekly_plan.value.entries()) {
      const expected = filterEnabled
        ? openFamilies[index].flatMap((family) => [`PR-${family}-1`, `PR-${family}-2`])
        : CHIP_STAGES
      expect(plan.stage).toEqual([...expected, '1-7'])
      expect(plan.stage).not.toContain('Annihilation')
    }
  })
})
