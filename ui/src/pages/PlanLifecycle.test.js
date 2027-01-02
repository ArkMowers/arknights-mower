import { afterEach, expect, it, onTestFinished, vi } from 'vitest'
import { createRenderer, ref, ssrContextKey } from 'vue'
import { createPinia, disposePinia } from 'pinia'
import { routerKey } from 'vue-router'
import { useMowerStore } from '@/stores/mower'
import { usePlanStore, useRescuePlanStore } from '@/stores/plan'
import { useConfigStore } from '@/stores/config'
import Plan from './Plan.vue'

const error = vi.hoisted(() => vi.fn())
vi.mock('naive-ui', async (original) => ({
  ...(await original()),
  useDialog: () => ({}),
  useMessage: () => ({ error }),
  useLoadingBar: () => ({})
}))

const renderer = createRenderer({
  createComment: () => ({}),
  insert() {},
  remove() {},
  parentNode() {},
  nextSibling() {}
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  error.mockClear()
})

function mountPlan(rescue = true, conflict = '') {
  vi.useFakeTimers()
  const listeners = new EventTarget()
  const add = vi.spyOn(listeners, 'addEventListener')
  const remove = vi.spyOn(listeners, 'removeEventListener')
  vi.stubGlobal('document', listeners)
  const pinia = createPinia()
  onTestFinished(() => disposePinia(pinia))
  const app = renderer.createApp({ ...Plan, render: () => null }, { rescue })
  app.use(pinia)
  app.provide(ssrContextKey, { modules: new Set() })
  app.provide(routerKey, {})
  app.provide('loaded', ref(false))
  app.provide('mobile', ref(false))
  app.provide('token', '')
  app.provide('axios', {})
  const loading = Promise.withResolvers()
  const plan = app.runWithContext(() => (rescue ? useRescuePlanStore() : usePlanStore()))
  plan.save_conflict = conflict
  vi.spyOn(plan, 'load_plan').mockReturnValue(loading.promise)
  vi.spyOn(plan, 'load_operators').mockResolvedValue()
  const status = vi.spyOn(useMowerStore(), 'get_running').mockResolvedValue()
  const page = app.mount({}).$.setupState
  return { app, loading, status, add, remove, page, plan }
}

it.each([false, true])('冲突后重新打开保留草稿和对应的宿舍黑名单，救急 %s', async (rescue) => {
  const { app, plan, page } = mountPlan(rescue, '排班已在别处更新，本页修改未保存')
  useConfigStore().free_blacklist = ['夕']
  if (rescue) plan.rescue_free_blacklist = ['年']
  expect(plan.load_plan).not.toHaveBeenCalled()
  expect(page.edit_locked).toBe(true)
  expect(page.rescue_ready).toBe(true)
  plan.plan = plan.fill_empty({ central: { plans: [{ agent: '令' }] } })
  const save = vi.spyOn(plan, 'save_plan')
  const link = { click: vi.fn(), setAttribute: vi.fn() }
  const url = { createObjectURL: vi.fn(() => 'blob:plan'), revokeObjectURL: vi.fn() }
  vi.stubGlobal('window', { URL: url })
  document.createElement = () => link
  document.body = { appendChild: vi.fn(), removeChild: vi.fn() }
  await page.export_json()
  expect(save).not.toHaveBeenCalled()
  expect(link.setAttribute).toHaveBeenCalledWith('download', 'plan-draft.json')
  expect(link.click).toHaveBeenCalledOnce()
  const blob = url.createObjectURL.mock.calls[0][0]
  const draft = JSON.parse(await blob.text())
  expect(draft.plan1.central.plans[0].agent).toBe('令')
  expect(draft.conf.free_blacklist).toBe(rescue ? '年' : '夕')
  expect(url.revokeObjectURL).toHaveBeenCalledWith('blob:plan')
  app.unmount()
})

it.each(['success', 'failure'])('离开救急排班后忽略迟到的加载结果 %s', async (result) => {
  const { app, loading, status, add } = mountPlan()
  app.unmount()
  if (result === 'success') loading.resolve()
  else loading.reject(new Error('加载失败'))
  await vi.advanceTimersByTimeAsync(10000)
  expect(status).not.toHaveBeenCalled()
  expect(add).not.toHaveBeenCalled()
  expect(error).not.toHaveBeenCalled()
  expect(vi.getTimerCount()).toBe(0)
})

it('在救急排班页面中收到加载失败时提示用户', async () => {
  const { app, loading } = mountPlan()
  loading.reject(new Error('加载失败'))
  await vi.advanceTimersByTimeAsync(0)
  expect(error).toHaveBeenCalledWith('救急排班加载失败：加载失败')
  app.unmount()
  expect(vi.getTimerCount()).toBe(0)
})

it.each([true, false])('排班加载完成后轮询，离开时停止并移除监听器 rescue=%s', async (rescue) => {
  const { app, loading, status, add, remove } = mountPlan(rescue)
  loading.resolve()
  await vi.advanceTimersByTimeAsync(5000)
  expect(status).toHaveBeenCalledTimes(2)
  expect(add.mock.calls.map(([event]) => event)).toEqual(['pointerdown', 'keydown'])
  app.unmount()
  await vi.advanceTimersByTimeAsync(10000)
  expect(status).toHaveBeenCalledTimes(2)
  expect(remove.mock.calls).toEqual(add.mock.calls)
})
