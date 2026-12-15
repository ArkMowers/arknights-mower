import { setImmediate as flushRequests } from 'node:timers/promises'
import { createPinia, disposePinia } from 'pinia'
import { createRenderer, createSSRApp, h, ref, ssrContextKey } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import axios from 'axios'
import { useConfigStore } from '@/stores/config'
import { useResourceVersionStore } from '@/stores/resourceVersion'
import WeeklyPlanSelector from './WeeklyPlanSelector.vue'
import MaaStageInventory from './MaaStageInventory.vue'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), patch: vi.fn() } }))
vi.mock('naive-ui', () => {
  const stub = () => null
  return {
    NButton: stub,
    NDatePicker: (props) => datePicker(props),
    NIcon: stub,
    NInput: stub,
    NModal: stub,
    NSelect: stub,
    NSwitch: stub,
    NTooltip: stub,
    useMessage: () => ({ success: vi.fn(), error: vi.fn() })
  }
})

const datePicker = vi.fn(() => null)
const renderer = createRenderer({ createElement: () => ({}), insert() {}, remove() {} })
const mounted = []
const fallbackPart = { part: 'fallback' }
const weeklyPlansUrl = expect.stringMatching(/\/weekly-plans$/)
const fallbackUrl = expect.stringMatching(/\/weekly-plans\/activity-fallback$/)
let pinia, config, resource

function deferNextRead() {
  let finish
  axios.get.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve
    })
  )
  return finish
}

function mountSetup(component, props) {
  const app = renderer.createApp({ ...component, render: () => h('div') }, props)
  app.use(pinia)
  app.provide(ssrContextKey, { modules: new Set() })
  app.mount({})
  mounted.push(app)
  return app._instance.setupState
}

async function pickerProps(bindings) {
  // 用已挂载实例的状态渲染实际模板，检查日期控件收到的值和更新事件。
  const app = createSSRApp({ ...WeeklyPlanSelector, setup: () => bindings }, fallbackPart)
  datePicker.mockClear()
  await renderToString(app)
  return datePicker.mock.lastCall?.[0]
}

function weeklyPlanMetadata(endTime, switchTimes = {}) {
  return {
    data: {
      plans: ['活动', '常规'],
      activity_fallbacks: { 活动: '常规' },
      activity_fallback_switch_times: switchTimes,
      activity_plan_end_times: { 活动: endTime },
      inventory_config: { enabled: false, limit_rules: [] }
    }
  }
}

beforeEach(() => {
  pinia = createPinia()
  const app = createSSRApp({}).use(pinia)
  app.provide('loaded', ref(false))
  config = app.runWithContext(() => useConfigStore(pinia))
  resource = useResourceVersionStore(pinia)
  config.$patch({
    maa_event_shop: { enable: false, switch_source: '', blacklist: ['家具零件'] },
    maa_weekly_plan: [{ weekday: '周一', stage: ['YW-8'] }],
    maa_weekly_plan_active: '活动',
    maa_weekly_plan_options: ['活动', '常规'],
    maa_weekly_plan_activity_fallbacks: { 活动: '常规' },
    maa_weekly_plan_activity_end_times: { 活动: 200 },
    maa_stage_inventory_enable: true
  })
  axios.get.mockReset().mockResolvedValue({ data: { stages: [], items: [] } })
  axios.post.mockReset()
  axios.patch.mockReset()
})

afterEach(() => {
  for (const app of mounted.splice(0)) app.unmount()
  disposePinia(pinia)
})

describe('活动数据随资源版本刷新', () => {
  it('资源切换后更新默认结束时间，保留自定切换时间', async () => {
    mountSetup(WeeklyPlanSelector, { part: 'plan' })
    const selector = mountSetup(WeeklyPlanSelector, fallbackPart)
    config.maa_stage_limit_rules = [{ stage: 'YW-8', items: [] }]
    expect((await pickerProps(selector)).value).toBe(200000)
    expect(axios.get).not.toHaveBeenCalled()

    axios.get.mockResolvedValue(weeklyPlanMetadata(300))
    resource.info.current_version = 'new'
    await flushRequests()
    expect((await pickerProps(selector)).value).toBe(300000)
    expect(axios.get).toHaveBeenCalledExactlyOnceWith(weeklyPlansUrl)

    const custom = { 活动: 500 }
    axios.post.mockResolvedValueOnce(weeklyPlanMetadata(300, custom))
    await (await pickerProps(selector))['onUpdate:value'](500000)
    expect(axios.post).toHaveBeenCalledExactlyOnceWith(fallbackUrl, {
      source: '活动',
      target: '常规',
      switch_time: 500
    })

    axios.get.mockResolvedValue(weeklyPlanMetadata(400, custom))
    resource.info.current_version = 'newer'
    await vi.waitFor(() => expect(config.maa_weekly_plan_activity_end_times).toEqual({ 活动: 400 }))
    expect(axios.get.mock.calls).toEqual([[weeklyPlansUrl], [weeklyPlansUrl]])
    expect((await pickerProps(selector)).value).toBe(500000)
    expect(config.maa_weekly_plan).toEqual([{ weekday: '周一', stage: ['YW-8'] }])
    expect(config.maa_stage_inventory_enable).toBe(true)
    expect(config.maa_stage_limit_rules).toEqual([{ stage: 'YW-8', items: [] }])
    expect(axios.post).toHaveBeenCalledTimes(1)
    expect(axios.patch).not.toHaveBeenCalled()

    axios.post.mockResolvedValueOnce(weeklyPlanMetadata(400))
    await (await pickerProps(selector))['onUpdate:value'](null)
    expect(axios.post).toHaveBeenLastCalledWith(fallbackUrl, {
      source: '活动',
      target: '常规',
      switch_time: null
    })
    expect((await pickerProps(selector)).value).toBe(400000)
  })

  it('lets the current weekly plan opt into shop completion switching independently of redemption', () => {
    const selector = mountSetup(WeeklyPlanSelector, fallbackPart)
    expect(selector.shopSwitchEnabled).toBe(false)
    selector.shopSwitchEnabled = true
    expect(config.maa_event_shop.switch_source).toBe('活动')
    expect(config.maa_event_shop.enable).toBe(false)
    expect(config.maa_event_shop.blacklist).toEqual(['家具零件'])
    config.maa_weekly_plan_active = '常规'
    expect(selector.shopSwitchEnabled).toBe(false)
    config.maa_weekly_plan_active = '活动'
    expect(selector.shopSwitchEnabled).toBe(true)
    selector.shopSwitchEnabled = false
    expect(config.maa_event_shop.switch_source).toBe('')
    expect(config.maa_weekly_plan_activity_fallbacks).toEqual({ 活动: '常规' })
    expect(config.maa_weekly_plan_activity_switch_times).toEqual({})
  })

  it('按活动分别绑定关卡，切换活动和刷新资源都保留已有规则', async () => {
    const current = {
      name: '星星不愿入睡',
      activity_end_ts: 200,
      members: [
        { stage: 'DS-7', ratio: 0 },
        { stage: 'DS-6', ratio: 0 }
      ]
    }
    const rerun = {
      name: '未许之地·复刻',
      activity_end_ts: 300,
      preloaded: true,
      members: [
        { stage: 'UR-8', ratio: 0 },
        { stage: 'UR-7', ratio: 0 }
      ]
    }
    config.maa_stage_ratio_rules = []
    axios.get.mockResolvedValue({
      data: { activity_ratio_suggestions: [current, rerun], activity_ratio_suggestion: current }
    })
    const inventory = mountSetup(MaaStageInventory)
    await flushRequests()
    expect(inventory.selectedActivity).toBe(current.name)
    expect(inventory.activityOptions.map((option) => option.label)).toEqual([
      '星星不愿入睡',
      '未许之地·复刻（预载）'
    ])
    inventory.applyActivityRatioSuggestion()
    inventory.selectedActivity = rerun.name
    expect(config.maa_stage_ratio_rules).toHaveLength(1)
    inventory.applyActivityRatioSuggestion()
    expect(config.maa_stage_ratio_rules).toEqual([
      { name: current.name, enabled: true, activity_end_ts: 200, members: current.members },
      { name: rerun.name, enabled: true, activity_end_ts: 300, members: rerun.members }
    ])
    config.maa_stage_ratio_rules[1].members[0].ratio = 3
    expect(rerun.members[0].ratio).toBe(0)
    axios.get.mockResolvedValue({ data: { activity_ratio_suggestions: [current] } })
    resource.info.current_version = 'new'
    await flushRequests()
    expect(inventory.selectedActivity).toBe(current.name)
    expect(config.maa_stage_ratio_rules[1].members[0].ratio).toBe(3)
    expect(config.maa_weekly_plan).toEqual([{ weekday: '周一', stage: ['YW-8'] }])
  })

  it('换日重读后只清理已结束的一键绑定', async () => {
    const manual = { name: '手动', members: [{ stage: 'DS-7', ratio: 1 }] }
    const rerun = { name: '复刻', activity_end_ts: 300, members: [{ stage: 'UR-8', ratio: 3 }] }
    config.maa_stage_ratio_rules = [manual, { ...manual, activity_end_ts: 200 }, rerun]
    axios.get.mockResolvedValueOnce({ data: { server_ts: 200 } })
    const inventory = mountSetup(MaaStageInventory, { gameDate: '2026-12-15' })
    await flushRequests()
    expect(config.maa_stage_ratio_rules).toHaveLength(3)
    axios.get.mockResolvedValueOnce({ data: { server_ts: 201 } })
    mounted.at(-1)._instance.props.gameDate = '2026-12-16'
    await flushRequests()
    expect(inventory.loading).toBe(false)
    expect(config.maa_stage_ratio_rules).toEqual([manual, rerun])
  })

  it('旧库存请求迟到时保留新资源建议', async () => {
    const finishOld = deferNextRead()
    const inventory = mountSetup(MaaStageInventory)
    const suggestion = { name: '昨日海', members: [{ stage: 'YW-8' }] }
    axios.get.mockResolvedValue({
      data: { stages: [], items: [], activity_ratio_suggestion: suggestion }
    })
    resource.info.current_version = 'new'
    await vi.waitFor(() => expect(inventory.activityRatioSuggestion).toEqual(suggestion))
    finishOld({ data: { stages: [], items: [] } })
    await flushRequests()
    expect(inventory.activityRatioSuggestion).toEqual(suggestion)
  })

  it('资源切换后重读库存活动建议，保留已编辑规则', async () => {
    const inventory = mountSetup(MaaStageInventory)
    await vi.waitFor(() => expect(inventory.loading).toBe(false))
    config.maa_stage_limit_rules = [{ stage: 'YW-8', items: [] }]
    const suggestion = { name: '昨日海', members: [{ stage: 'YW-8' }] }
    axios.get.mockResolvedValue({
      data: {
        stages: [{ value: 'YW-8' }],
        items: [],
        activity_ratio_suggestion: suggestion
      }
    })
    resource.info.current_version = 'new'
    await vi.waitFor(() => expect(inventory.activityRatioSuggestion).toEqual(suggestion))
    expect(inventory.stageOptions).toEqual([{ value: 'YW-8' }])
    expect(axios.get).toHaveBeenCalledTimes(2)
    expect(config.maa_stage_limit_rules).toEqual([{ stage: 'YW-8', items: [] }])
  })
})
