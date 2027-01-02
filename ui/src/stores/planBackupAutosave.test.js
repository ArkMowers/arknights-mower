import { afterEach, expect, it, vi } from 'vitest'
import { computed, createApp, nextTick, ref, watchEffect } from 'vue'
import { createPinia } from 'pinia'
import axios from 'axios'
import { usePlanStore, useRescuePlanStore } from './plan'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }))

let store
afterEach(() => {
  store?.$dispose()
  vi.resetAllMocks()
})

async function flush() {
  await nextTick()
  await store.wait_for_plan_save()
  return axios.post.mock.lastCall[1]
}

async function setup(rescue = false) {
  const app = createApp({})
  app.use(createPinia())
  const loaded = ref(false)
  app.provide('loaded', loaded)
  store = app.runWithContext(() => (rescue ? useRescuePlanStore() : usePlanStore()))
  axios.post.mockResolvedValue({ data: {} })
  axios.get.mockResolvedValue({
    data: {
      conf: {},
      plan1: {},
      backup_plans: ['白班', '夜班'].map((name) => ({
        name,
        conf: { workaholic: '令' },
        plan: {
          central: {
            name: '控制中枢',
            plans: [{ agent: '阿米娅', group: '中枢', replacement: ['陈'] }]
          }
        },
        trigger: { args: ['1'] }
      }))
    }
  })
  await store.load_plan()
  loaded.value = true
  await nextTick()
  await store.wait_for_plan_save()
  expect(axios.post).not.toHaveBeenCalled()
  await store.save_plan()
  expect(axios.post).toHaveBeenCalledOnce()
}

it.each([false, true])(
  '排序后按新顺序保存副表，删除和释放后停止监听（救急 %s）',
  async (rescue) => {
    await setup(rescue)
    const [day, night] = store.backup_plans
    store.backup_plans.reverse()
    expect((await flush()).backup_plans.map((b) => b.name)).toEqual(['夜班', '白班'])
    day.name = '早班'
    night.trigger.args.push('2')
    const saved = await flush()
    expect(saved.backup_plans[0].trigger.args).toEqual(['1', '2'])
    expect(saved.backup_plans[1].name).toBe('早班')
    expect(axios.post).toHaveBeenCalledTimes(3)

    store.backup_plans.splice(0, 1)
    expect((await flush()).backup_plans).toHaveLength(1)
    night.name = '已删除'
    await flush()
    expect(axios.post).toHaveBeenCalledTimes(4)

    day.plan.central.plans[0].replacement.push('红')
    expect((await flush()).backup_plans[0].plan.central.plans[0].replacement).toEqual(['陈', '红'])
    store.$dispose()
    day.name = '已释放'
    await nextTick()
    await Promise.resolve()
    expect(axios.post).toHaveBeenCalledTimes(5)
  }
)

it('暂停期间手动保存读取同轮最新编辑，快照与调用方隔离', async () => {
  await setup()
  const first = axios.post.mock.lastCall[1]
  store.autosave_paused = true
  await nextTick()
  const saving = store.save_plan()
  const backup = store.backup_plans[0]
  backup.name = '上午'
  backup.conf.workaholic.push('红')
  await saving
  const second = axios.post.mock.lastCall[1]
  expect(first.backup_plans[0].name).toBe('白班')
  expect(second.backup_plans[0].name).toBe('上午')
  expect(second.backup_plans[0].conf.workaholic).toBe('令,红')
  second.backup_plans[1].trigger.args.push('外部改动')
  store.build_plan().backup_plans[1].conf.workaholic = ''
  backup.plan.central.plans[0].group_bindings = [{ group: '替班', replacement: ['砾'] }]
  await nextTick()
  expect(axios.post).toHaveBeenCalledTimes(2)
  store.autosave_paused = false
  const last = await flush()
  expect(last.backup_plans[1].trigger.args).toEqual(['1'])
  expect(last.backup_plans[1].conf.workaholic).toBe('令')
  expect(last.backup_plans[0].plan.central.plans[0].group_bindings[0].replacement).toEqual(['砾'])
  expect(axios.post).toHaveBeenCalledTimes(3)
})

it('副表转换失败后重试仍报告错误，修正后可以保存', async () => {
  await setup()
  store.autosave_paused = true
  await nextTick()
  const backup = store.backup_plans[0]
  backup.conf.workaholic = null
  await expect(store.save_plan()).rejects.toThrow()
  await expect(store.save_plan()).rejects.toThrow()
  expect(axios.post).toHaveBeenCalledOnce()
  backup.conf.workaholic = ['陈']
  await store.save_plan()
  expect(axios.post.mock.lastCall[1].backup_plans[0].conf.workaholic).toBe('陈')
})

it('重命名和排序时不重新读取未编辑副表里的干员', async () => {
  await setup()
  const [day, night] = store.backup_plans
  const readAgent = vi.fn(() => '陈')
  night.plan.central.plans[0] = {
    get agent() {
      return readAgent()
    },
    replacement: []
  }
  expect((await flush()).backup_plans[1].plan.central.plans[0].agent).toBe('陈')
  expect(readAgent).toHaveBeenCalled()
  readAgent.mockClear()
  day.name = '早班'
  expect((await flush()).backup_plans[0].name).toBe('早班')
  store.backup_plans.reverse()
  expect((await flush()).backup_plans[0].plan.central.plans[0].agent).toBe('陈')
  expect(readAgent).not.toHaveBeenCalled()
})

it('保存期间换入另一份副表，只追加一次保存并继续监听新副表', async () => {
  await setup()
  let finish
  axios.post.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve
      })
  )
  const [old] = store.backup_plans
  old.name = '早班'
  await nextTick()
  await Promise.resolve()
  expect(axios.post).toHaveBeenCalledTimes(2)
  store.backup_plans[0] = { ...old, name: '午班', trigger: { args: ['1'] } }
  await nextTick()
  store.backup_plans[0].trigger.args.push('2')
  await nextTick()
  expect(axios.post).toHaveBeenCalledTimes(2)
  finish({ data: {} })
  expect((await flush()).backup_plans[0].trigger.args).toEqual(['1', '2'])
  expect(axios.post).toHaveBeenCalledTimes(3)
  old.trigger.args.push('3')
  await flush()
  expect(axios.post).toHaveBeenCalledTimes(3)
  store.backup_plans[0].trigger.args.push('4')
  expect((await flush()).backup_plans[0].trigger.args).toEqual(['1', '2', '4'])
})

it.each([false, true])(
  '页面读取副表转换错误后，修正名单可恢复显示和保存（救急 %s）',
  async (rescue) => {
    await setup(rescue)
    store.autosave_paused = true
    await nextTick()

    // 设施等级组件在计算属性中读取排班，渲染时再读取该计算属性。
    const state = computed(() => {
      try {
        return { names: store.build_plan().backup_plans[0].conf.workaholic }
      } catch (error) {
        return { error }
      }
    })
    let visible
    const stop = watchEffect(() => {
      visible = state.value
    })
    try {
      expect(visible.names).toBe('令')
      const backup = store.backup_plans[0]
      backup.conf.workaholic = null
      await nextTick()
      expect(visible.error).toBeInstanceOf(TypeError)
      await expect(store.save_plan()).rejects.toThrow()
      await expect(store.save_plan()).rejects.toThrow()
      expect(axios.post).toHaveBeenCalledOnce()
      backup.conf.workaholic = ['陈']
      await nextTick()
      expect(visible.names).toBe('陈')
      await store.save_plan()
      expect(axios.post.mock.lastCall[1].backup_plans[0].conf.workaholic).toBe('陈')
    } finally {
      stop()
    }
  }
)

it('前一份副表名单转换失败后，救急排班仍保留后续副表已经使用过的岗位', async () => {
  await setup(true)
  store.autosave_paused = true
  await nextTick()
  const [day, night] = store.backup_plans
  day.conf.workaholic = null
  night.plan.central.plans[4].agent = '陈'
  await expect(store.save_plan()).rejects.toThrow()
  expect(axios.post).toHaveBeenCalledOnce()
  night.plan.central.plans[4].agent = ''
  day.conf.workaholic = []
  await store.save_plan()
  const saved = axios.post.mock.lastCall[1].backup_plans[1].plan.central
  expect(saved.plans.map((slot) => slot.agent)).toEqual(['阿米娅', '', '', '', ''])
})
