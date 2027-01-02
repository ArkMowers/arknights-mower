import { afterEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from '@vue/server-renderer'
import axios from 'axios'
import { CONFIG_GENERATION_HEADER } from '@/composables/configProfiles'
import PlanImportButton from './PlanImportButton.vue'

const { message, config } = vi.hoisted(() => ({
  message: { success: vi.fn(), error: vi.fn() },
  config: { load_config: vi.fn() }
}))
vi.mock('naive-ui', async (original) => ({ ...(await original()), useMessage: () => message }))
vi.mock('@/stores/config', () => ({ useConfigStore: () => config }))

async function setup(rescue = false) {
  const plan = { sub_plan: 1, load_plan: vi.fn() }
  const saves = { pauseAndDrain: vi.fn(), resume: vi.fn() }
  const adapter = vi.fn(async () => ({ data: '排班已加载', status: 200 }))
  const client = axios.create({ adapter })
  const api = {}
  vi.stubGlobal('window', { pywebview: { api } })
  let button
  const app = createSSRApp(
    {
      ...PlanImportButton,
      setup(props, ctx) {
        button = PlanImportButton.setup(props, ctx)
        return button
      }
    },
    { rescue, saves }
  )
  app.provide('axios', client)
  app.provide('planStore', plan)
  await renderToString(app)
  button.input.value = { click: vi.fn() }
  client.defaults.headers.common.token = 'page-token'
  client.defaults.headers.common[CONFIG_GENERATION_HEADER] = 'activated-page-generation'
  return { api, plan, button, saves, adapter }
}

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

describe('排班文件导入', () => {
  it.each([false, true])(
    '从桌面窗口选择文件并在重新加载后恢复自动保存，救急排班 %s',
    async (rescue) => {
      const { api, plan, button, saves, adapter } = await setup(rescue)
      api.choose_plan_file = vi.fn().mockResolvedValue({ name: '排班.jpg', content: '/9gA' })
      await Promise.all([button.importPlan(), button.importPlan()])
      expect(api.choose_plan_file).toHaveBeenCalledOnce()
      expect(button.input.value.click).not.toHaveBeenCalled()
      expect(adapter).toHaveBeenCalledOnce()
      const [request] = adapter.mock.calls[0]
      expect(request.method).toBe('post')
      expect(request.url).toBe(
        `${import.meta.env.VITE_HTTP_URL}/import${rescue ? '?rescue=1' : ''}`
      )
      expect(request.headers.get('token')).toBe('page-token')
      expect(request.headers.get(CONFIG_GENERATION_HEADER)).toBe('activated-page-generation')
      const file = request.data.get('img')
      expect(file.name).toBe('排班.jpg')
      expect(new Uint8Array(await file.arrayBuffer())).toEqual(new Uint8Array([255, 216, 0]))
      expect(saves.pauseAndDrain).toHaveBeenCalledBefore(adapter)
      expect(config.load_config).toHaveBeenCalledTimes(rescue ? 0 : 1)
      expect(plan.sub_plan).toBe('main')
      expect(plan.load_plan).toHaveBeenCalledWith({ afterImport: true })
      expect(plan.load_plan).toHaveBeenCalledBefore(saves.resume)
      expect(message.success).toHaveBeenCalledOnce()
    }
  )

  it('取消、读取失败和再次选择不触发额外上传', async () => {
    const { api, button, saves, adapter } = await setup()
    api.choose_plan_file = vi
      .fn()
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce({ error: '读取失败' })
      .mockRejectedValueOnce(new Error())
    await button.importPlan()
    expect(message.error).not.toHaveBeenCalled()
    await button.importPlan()
    await button.importPlan()
    expect(message.error).toHaveBeenCalledTimes(2)
    expect(saves.pauseAndDrain).not.toHaveBeenCalled()
    expect(adapter).not.toHaveBeenCalled()
    expect(button.busy.value).toBe(false)
  })

  it('浏览器和旧窗口仍可重复选择同一文件，拖放直接使用提供的文件', async () => {
    const { button, adapter } = await setup()
    const target = { files: [new File(['{}'], 'plan.json')], value: 'plan.json' }
    await button.importPlan()
    expect(button.input.value.click).toHaveBeenCalledOnce()
    await button.fileChanged({ target })
    expect(target.value).toBe('')
    await button.importPlan(target.files[0])
    expect(adapter).toHaveBeenCalledTimes(2)
    for (const [request] of adapter.mock.calls) {
      expect(request.data.get('img').name).toBe('plan.json')
      expect(request.headers.get(CONFIG_GENERATION_HEADER)).toBe('activated-page-generation')
    }
  })

  it.each([false, true])(
    '导入失败后恢复保存，写入成功但重读失败时保持暂停，救急 %s',
    async (rescue) => {
      const { plan, button, saves, adapter } = await setup(rescue)
      const file = new File(['{}'], 'plan.json')
      adapter.mockResolvedValueOnce({ data: '排班表导入失败：高级设置无效', status: 200 })
      await button.importPlan(file)
      expect(message.error).toHaveBeenCalledWith('排班表导入失败：高级设置无效')
      expect(plan.load_plan).not.toHaveBeenCalled()
      expect(saves.resume).toHaveBeenCalledOnce()
      plan.load_plan.mockRejectedValueOnce(new Error())
      await button.importPlan(file)
      expect(message.error).toHaveBeenCalledWith(
        '排班已导入，但页面未能加载新内容。自动保存已暂停，请刷新页面后再编辑。'
      )
      expect(message.success).not.toHaveBeenCalled()
      expect(saves.resume).toHaveBeenCalledOnce()
    }
  )

  it('普通排班导入后高级设置读取失败，保留暂停', async () => {
    const { plan, button, saves } = await setup()
    config.load_config.mockRejectedValueOnce(new Error('读取失败'))
    await button.importPlan(new File(['{}'], 'plan.json'))
    expect(plan.load_plan).not.toHaveBeenCalled()
    expect(saves.resume).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith(
      '排班已导入，但页面未能加载新内容。自动保存已暂停，请刷新页面后再编辑。'
    )
  })

  it('导入前保存失败不上传，上传失败恢复自动保存并保留当前副表', async () => {
    const { plan, button, saves, adapter } = await setup()
    const file = new File(['{}'], 'plan.json')
    saves.pauseAndDrain.mockRejectedValueOnce(new Error('保存失败'))
    await button.importPlan(file)
    expect(adapter).not.toHaveBeenCalled()
    expect(saves.resume).not.toHaveBeenCalled()
    adapter.mockRejectedValueOnce(new Error('network'))
    await button.importPlan(file)
    expect(saves.resume).toHaveBeenCalledOnce()
    expect(plan.sub_plan).toBe(1)
    expect(plan.load_plan).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('排班表上传失败')
  })
})
