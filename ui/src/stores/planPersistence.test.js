import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick, reactive, ref } from 'vue'
import { createPinia } from 'pinia'
import axios from 'axios'
import { useConfigStore } from './config'
import { usePlanStore, useRescuePlanStore } from './plan'
import { createSaveCoordinator } from '@/utils/configPersistence'
import {
  apply_operator_replace,
  collect_plan_operators,
  operatorReplacementState
} from '@/utils/plan_edit'

vi.mock('axios', () => ({ default: { post: vi.fn(), patch: vi.fn(), get: vi.fn() } }))

let stores = []
afterEach(() => {
  stores.forEach((store) => store.$dispose())
  stores = []
  vi.restoreAllMocks()
  vi.resetAllMocks()
})

function deferred() {
  let resolve
  let reject
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function setup() {
  const loaded = ref(false)
  const app = createApp({})
  app.use(createPinia())
  app.provide('loaded', loaded)
  const [normal, rescue] = app.runWithContext(() => [usePlanStore(), useRescuePlanStore()])
  stores = [normal, rescue]
  for (const store of stores) store.plan = store.fill_empty({})
  axios.post.mockResolvedValue({ data: {} })
  return { normal, rescue, loaded, app }
}

describe('schedule save coalescing', () => {
  it('一键替换同步保存普通排班、高级设置和分组条件，救急排班只改自身', async () => {
    const { normal, rescue, loaded, app } = setup()
    const config = app.runWithContext(() => useConfigStore())
    stores.push(config)
    config.maa_mall_buy = []
    config.maa_mall_blacklist = []
    config.free_blacklist = ['阿']
    config.favorite = ['阿', '阿米娅']
    config.dorm_isolation = [
      ['阿', '令'],
      ['阿', '夕']
    ]
    config.fodder_operators = ['阿']
    normal.set_advanced_settings_source(() => config.build_advanced_settings())
    normal.plan.central.plans[0].agent = '阿'
    normal.refresh_trading = ['阿']
    normal.backup_groups.push({
      id: 'custom',
      name: '阿',
      exclusive_with: [],
      trigger: { left: "op_data.operators['阿'].is_working()" }
    })
    rescue.rescue_free_blacklist = ['阿']
    rescue.plan.central.plans[0].agent = '阿'
    axios.patch.mockResolvedValue({ data: {} })
    loaded.value = true
    const saves = createSaveCoordinator(config, normal)
    await saves.drain()
    axios.post.mockClear()
    axios.patch.mockClear()

    apply_operator_replace(operatorReplacementState(normal, config), '阿', '令')
    await saves.drain()
    expect(axios.patch).toHaveBeenCalledExactlyOnceWith(expect.stringMatching(/\/conf$/), {
      free_blacklist: '令',
      favorite: '令,阿米娅',
      dorm_isolation: [['令'], ['令', '夕']]
    })
    expect(axios.post).toHaveBeenCalledTimes(1)
    const saved = axios.post.mock.lastCall[1]
    expect(saved.advanced_settings).toMatchObject({
      favorite: '令,阿米娅',
      dorm_isolation: [['令'], ['令', '夕']]
    })
    expect(saved.plan1.central.plans[0].agent).toBe('令')
    expect(saved.conf.refresh_trading).toBe('令')
    expect(saved.backup_groups[1]).toMatchObject({
      name: '阿',
      trigger: { left: "op_data.operators['令'].is_working()" }
    })
    expect(config.fodder_operators).toEqual(['阿'])
    expect(rescue.plan.central.plans[0].agent).toBe('阿')

    const rescueState = operatorReplacementState(rescue, null)
    expect(collect_plan_operators(rescueState)).not.toContain('阿米娅')
    apply_operator_replace(rescueState, '阿', '夕')
    await rescue.save_plan()
    await saves.drain()
    const payload = axios.post.mock.lastCall[1]
    expect(payload.plan1.central.plans[0].agent).toBe('夕')
    expect(payload.conf.free_blacklist).toBe('夕')
    expect(payload).not.toHaveProperty('advanced_settings')
    expect(axios.patch).toHaveBeenCalledTimes(1)
    expect(normal.build_plan()).toEqual(saved)
  })

  it('一键替换副表任务后自动保存新名字，重新载入保留任务位置与占位符', async () => {
    const { normal, loaded } = setup()
    axios.get.mockResolvedValue({
      data: {
        conf: {},
        plan1: {},
        backup_plans: [
          {
            conf: {},
            plan: {},
            task: { central: ['凯尔希·思衡托', '凯尔希', 'Current'], meeting: ['Free'] }
          },
          { conf: {}, plan: {}, task: { contact: ['凯尔希·思衡托'] } }
        ]
      }
    })
    await normal.load_plan()
    loaded.value = true
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledOnce())
    apply_operator_replace(
      { main_plan: normal.plan, backup_plans: normal.backup_plans },
      '凯尔希·思衡托',
      '阿米娅'
    )
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2))
    const payload = axios.post.mock.lastCall[1]
    expect(payload.backup_plans.map((backup) => backup.task)).toEqual([
      { central: ['阿米娅', '凯尔希', 'Current'], meeting: ['Free'] },
      { contact: ['阿米娅'] }
    ])
    loaded.value = false
    axios.get.mockResolvedValue({ data: structuredClone(payload) })
    await normal.load_plan()
    expect(normal.build_plan().backup_plans.map((backup) => backup.task)).toEqual(
      payload.backup_plans.map((backup) => backup.task)
    )
  })

  it('保存并重载各副表无人机设置，区分任意贸易站与继承', async () => {
    const { normal, loaded } = setup()
    axios.get.mockResolvedValue({
      data: {
        conf: {},
        plan1: {},
        backup_plans: [
          { conf: {}, plan: {} },
          { conf: { drone_room: 'room_1_1', drone_count_limit: 80 }, plan: {} }
        ]
      }
    })
    await normal.load_plan()
    loaded.value = true
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledOnce())
    Object.assign(normal.backup_plans[0].conf, { drone_room: '', drone_count_limit: 150 })
    Object.assign(normal.backup_plans[1].conf, { drone_room: null, drone_count_limit: null })
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2))
    const payload = axios.post.mock.lastCall[1]
    expect(payload.backup_plans[0].conf).toMatchObject({ drone_room: '', drone_count_limit: 150 })
    expect(payload.backup_plans[1].conf).toMatchObject({
      drone_room: null,
      drone_count_limit: null
    })
    loaded.value = false
    axios.get.mockResolvedValue({ data: structuredClone(payload) })
    await normal.load_plan()
    expect(normal.build_plan().backup_plans.map((backup) => backup.conf)).toEqual(
      payload.backup_plans.map((backup) => backup.conf)
    )
  })

  it('serializes and sends only the first and latest of eight edits while a request is pending', async () => {
    const { normal, loaded } = setup()
    const first = deferred()
    axios.post.mockReturnValueOnce(first.promise)
    normal.plan.central.plans[0].agent = '阿米娅'
    loaded.value = true
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1))
    const stringify = vi.spyOn(JSON, 'stringify')

    for (let index = 1; index < 8; index += 1) {
      normal.plan.central.plans[0].group = `编组${index}`
      await nextTick()
    }
    const draining = normal.wait_for_plan_save()
    expect(axios.post).toHaveBeenCalledTimes(1)
    expect(axios.post.mock.calls[0][1].plan1.central.plans[0].group).toBe('')
    const queuedSerializations = stringify.mock.calls.filter(
      ([value]) => value?.default === 'plan1'
    ).length

    first.resolve({ data: { saved: 'first' } })
    await draining

    expect(axios.post).toHaveBeenCalledTimes(2)
    expect(queuedSerializations).toBe(0)
    expect(axios.post.mock.lastCall[1].plan1.central.plans[0].group).toBe('编组7')
    expect(stringify.mock.calls.filter(([value]) => value?.default === 'plan1')).toHaveLength(1)
  })

  it('resolves merged callers with the latest response and propagates its failure', async () => {
    const { normal } = setup()
    const first = deferred()
    const latest = deferred()
    axios.post.mockReturnValueOnce(first.promise).mockReturnValueOnce(latest.promise)
    const saving = normal.save_plan()
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1))
    normal.ling_xi = 2
    const pending = normal.save_plan()
    normal.ling_xi = 3
    const merged = normal.save_plan()
    const failures = [
      expect(pending).rejects.toThrow('save failed'),
      expect(merged).rejects.toThrow('save failed')
    ]

    first.resolve({ data: { saved: 'first' } })
    await expect(saving).resolves.toEqual({ data: { saved: 'first' } })
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2))
    expect(axios.post.mock.lastCall[1].conf.ling_xi).toBe(3)
    latest.reject(new Error('save failed'))
    await Promise.all(failures)
    await expect(normal.wait_for_plan_save()).rejects.toThrow('save failed')

    axios.post.mockResolvedValue({ data: { saved: 'retry' } })
    await expect(normal.save_plan()).resolves.toEqual({ data: { saved: 'retry' } })
  })

  it('continues saving the latest draft after the in-flight request fails', async () => {
    const { normal } = setup()
    const first = deferred()
    axios.post.mockReturnValueOnce(first.promise)
    const failure = expect(normal.save_plan()).rejects.toThrow('old save failed')
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1))
    normal.ling_xi = 2
    const saving = normal.save_plan()
    first.reject(new Error('old save failed'))
    await failure
    await saving
    expect(axios.post).toHaveBeenCalledTimes(2)
    expect(axios.post.mock.lastCall[1].conf.ling_xi).toBe(2)
  })

  it('drains the latest queued draft before paused stores can reload', async () => {
    const { normal, loaded } = setup()
    const first = deferred()
    const latest = deferred()
    axios.post.mockReturnValueOnce(first.promise).mockReturnValueOnce(latest.promise)
    loaded.value = true
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1))
    normal.ling_xi = 2
    await nextTick()
    normal.ling_xi = 3
    await nextTick()
    const config = reactive({ autosave_paused: false, flush_config_saves: vi.fn(async () => {}) })
    const coordinator = createSaveCoordinator(config, normal)
    let drained = false
    const draining = coordinator.pauseAndDrain().then(() => {
      drained = true
    })
    await nextTick()
    expect(normal.autosave_paused).toBe(true)
    first.resolve({ data: {} })
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2))
    expect(drained).toBe(false)
    expect(axios.post.mock.lastCall[1].conf.ling_xi).toBe(3)
    latest.resolve({ data: {} })
    await draining
    normal.ling_xi = 1
    await nextTick()
    expect(axios.post).toHaveBeenCalledTimes(2)
    coordinator.resume()
    await nextTick()
    await normal.wait_for_plan_save()
    expect(axios.post.mock.lastCall[1].conf.ling_xi).toBe(1)
  })

  it('keeps tracking nested plan and advanced-setting edits after a pending save completes', async () => {
    const { normal, loaded } = setup()
    const advanced = reactive({ dorm_isolation: [['红', '砾']] })
    normal.set_advanced_settings_source(() => advanced)
    axios.get.mockResolvedValue({
      data: { conf: {}, plan1: {}, backup_plans: [{ name: '副表', conf: {}, plan: {} }] }
    })
    await normal.load_plan()
    loaded.value = true
    await nextTick()
    await normal.wait_for_plan_save()
    normal.plan.central.plans[0].agent = '阿米娅'
    normal.plan.central.plans[0].replacement.push('红')
    normal.backup_plans[0].plan.central.plans[0].agent = '陈'
    advanced.dorm_isolation[0].push('斑点')
    await nextTick()
    await normal.wait_for_plan_save()

    const saved = axios.post.mock.lastCall[1]
    expect(saved.plan1.central.plans[0].replacement).toEqual(['红'])
    expect(saved.backup_plans[0].plan.central.plans[0].agent).toBe('陈')
    expect(saved.advanced_settings.dorm_isolation).toEqual([['红', '砾', '斑点']])
  })

  it('keeps normal and rescue pending requests independent', async () => {
    const { normal, rescue } = setup()
    const firstNormal = deferred()
    axios.post.mockImplementation((url) =>
      url.endsWith('/plan') ? firstNormal.promise : Promise.resolve({ data: {} })
    )
    const saving = normal.save_plan()
    await vi.waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1))
    normal.ling_xi = 2
    const pendingNormal = normal.save_plan()
    rescue.ling_xi = 3
    await rescue.save_plan()
    expect(axios.post.mock.lastCall[0]).toBe(`${import.meta.env.VITE_HTTP_URL}/rescue-plan`)
    expect(axios.post.mock.lastCall[1].conf.ling_xi).toBe(3)
    firstNormal.resolve({ data: {} })
    await saving
    await pendingNormal
    expect(axios.post.mock.lastCall[0]).toBe(`${import.meta.env.VITE_HTTP_URL}/plan`)
    expect(axios.post.mock.lastCall[1].conf.ling_xi).toBe(2)
  })
})
