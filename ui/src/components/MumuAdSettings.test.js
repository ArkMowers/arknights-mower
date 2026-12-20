import { afterEach, expect, it, vi } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import axios from 'axios'
import { createPreviewAdapter, createPreviewData } from '../../preview/mock'
import { configurationContext, searchConfiguration } from '@/configuration/catalog'
import MumuAdSettings from './MumuAdSettings.vue'

const mocks = vi.hoisted(() => ({ warning: vi.fn(), post: vi.fn() }))
vi.mock('naive-ui', async (original) => ({
  ...(await original()),
  useDialog: () => ({ warning: mocks.warning })
}))
vi.mock('vue', async (original) => {
  const vue = await original()
  return {
    ...vue,
    inject: (key, ...args) => (key === 'axios' ? mocks : vue.inject(key, ...args)),
    useSSRContext: () => ({ modules: new Set() }),
    onUnmounted: vi.fn()
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

function renderSettings(status = null, props = {}) {
  const settings = {
    ...MumuAdSettings,
    setup(props, context) {
      const component = MumuAdSettings.setup(props, context)
      component.status.value = status
      return component
    }
  }
  const app = createSSRApp({ render: () => h(settings, props) })
  setupCssRenderSsr(app)
  return renderToString(app)
}

it('offers one manual check without displaying unverified switch states', async () => {
  const html = await renderSettings()
  expect(html).toContain('检测状态')
  expect(html).not.toContain('未检测')
  expect(html).not.toContain('role="switch"')
  expect(html).toContain('模拟器渠道')
  expect(mocks.post).not.toHaveBeenCalled()
})

it('renders the four verified switches and a channel choice without separate apply buttons', async () => {
  const html = await renderSettings({
    startup: { state: 'applied', version: '6.8.8.0' },
    messages: { state: 'available' },
    telemetry: { state: 'applied' },
    updates: { state: 'available' },
    channel: { state: 'available', current: 'gw-win' }
  })
  expect(html).toContain('重新检测')
  expect(html).not.toMatch(/当前 Windows 账户|整台电脑|生效范围|发行渠道/)
  expect(html).toContain('模拟器渠道')
  expect(html).toContain('停止 Mower 任务')
  expect(html).toContain('搜索栏仍会显示')
  expect(html).toContain('消息中心的通知气泡')
  expect(html).toContain('使用统计和错误报告')
  expect(html).not.toContain('settings-group-footer')
  expect(html).not.toContain('6.8.8.0')
  expect(html).toContain('限制 MuMu 更新')
  expect(html.match(/role="switch"/g)).toHaveLength(4)
  expect(html.match(/aria-checked="true"/g)).toHaveLength(2)
  expect(html).toContain('官网渠道')
  expect(html).toContain('settings-choice')
  expect(html).not.toContain('未应用')
  expect(html).not.toContain('settings-row--stacked')
  expect(mocks.post).not.toHaveBeenCalled()
})

it('omits the manager subtitle when idle and shows the reason when changes are blocked', async () => {
  const status = { channel: { state: 'available', current: 'gw-win' } }
  const idle = await renderSettings(status, { description: '' })
  expect(idle).not.toContain('settings-group-description')
  const description = '请先停止管理器中的实例并退出 MuMu。'
  const locked = await renderSettings(status, { disabled: true, description })
  expect(locked).toContain(description)
})

it('offers recovery for interrupted writes while leaving conflicting entries alone', async () => {
  const html = await renderSettings({
    startup: { state: 'interrupted' },
    channel: { state: 'interrupted', current: 'gw-win', original: 'gw-win' },
    messages: { state: 'blocked', reason: 'hosts 已有相关条目' },
    updates: { state: 'interrupted', reason: '原有规则未生效' },
    telemetry: { state: 'available' }
  })
  expect(html).toContain('恢复开屏目录')
  expect(html).toContain('移除规则')
  expect(html).toContain('恢复原渠道')
  expect(html).toContain('hosts 已有相关条目')
  expect(html.match(/role="switch"/g)).toHaveLength(1)
  expect(html).not.toContain('settings-choice')
})

it('requires explicit consent and restores only the selected preview item', async () => {
  const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
  mocks.post.mockImplementation((...args) => client.post(...args))
  const component = MumuAdSettings.setup({ disabled: false }, { expose: () => {} })
  await component.run('status')
  const [startup, messages] = component.items
  component.confirm(messages)
  const prompt = mocks.warning.mock.calls[0][0]
  const content = await renderToString(prompt.content())
  expect(content).toContain('管理员授权')
  expect(content).toContain('整台电脑')
  expect(content).toContain('退出所有 MuMu 实例')
  expect(content).toContain('<li>mumu.nie.netease.com</li>')
  expect(content).toContain('<li>g.fp.ps.netease.com</li>')
  expect(mocks.post).toHaveBeenCalledTimes(1)
  await prompt.onPositiveClick()
  expect(component.status.value.messages.state).toBe('applied')
  component.confirm(startup)
  await mocks.warning.mock.lastCall[0].onPositiveClick()
  component.confirm(messages)
  await mocks.warning.mock.lastCall[0].onPositiveClick()
  expect(component.status.value.messages.state).toBe('available')
  expect(component.status.value.startup.state).toBe('applied')
  const html = await renderSettings(component.status.value)
  expect(html).not.toContain('settings-group-footer')
  expect(html).not.toContain('role="status"')
})

it('confirms the updater rule independently of hosts and channel changes', async () => {
  const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
  mocks.post.mockImplementation((...args) => client.post(...args))
  const component = MumuAdSettings.setup({ disabled: false }, { expose: () => {} })
  await component.run('status')
  const before = component.status.value
  const item = component.items.find(({ key }) => key === 'updates')
  component.confirm(item)
  const prompt = mocks.warning.mock.lastCall[0]
  expect(prompt.content).toContain('MuMuNxUpdater.exe')
  expect(prompt.content).toContain('手动检查更新')
  expect(prompt.content).toContain('管理员授权')
  expect(prompt.content).not.toMatch(/hosts|退出所有 MuMu 实例/)
  expect(mocks.post).toHaveBeenCalledTimes(1)
  await prompt.onPositiveClick()
  expect(mocks.post.mock.lastCall[1]).toEqual({ action: 'apply_updates' })
  expect(component.status.value).toEqual({ ...before, updates: { state: 'applied' } })
  component.confirm(item)
  const restore = mocks.warning.mock.lastCall[0]
  expect(restore.content).toContain('仅移除 Mower')
  await restore.onPositiveClick()
  expect(mocks.post.mock.lastCall[1]).toEqual({ action: 'restore_updates' })
  expect(component.status.value).toEqual(before)
})

it.each([
  ['arknights', '明日方舟', 'yxmrfz2'],
  ['onmyoji', '阴阳师', 'yx-yys']
])(
  'confirms the %s channel and restores the original value without elevation',
  async (id, name, code) => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    mocks.post.mockImplementation((...args) => client.post(...args))
    const component = MumuAdSettings.setup({ disabled: false }, { expose: () => {} })
    await component.run('status')
    expect(component.channel.value.current).toBe('gw-win')
    component.selectChannel(code)
    expect(component.channel.value.current).toBe('gw-win')
    const prompt = mocks.warning.mock.lastCall[0]
    expect(prompt.content).toContain(name)
    expect(prompt.content).toContain(code)
    expect(prompt.content).toContain('gw-win')
    expect(prompt.content).toContain('共用此安装目录')
    expect(prompt.content).toContain('下次启动')
    expect(prompt.content).not.toMatch(/当前账户|退出所有 MuMu 实例/)
    expect(prompt.content).not.toContain('管理员授权')
    expect(mocks.post).toHaveBeenCalledTimes(1)
    await prompt.onPositiveClick()
    expect(mocks.post.mock.lastCall[1]).toEqual({ action: 'apply_channel_' + id })
    expect(component.status.value.channel).toEqual({
      state: 'applied',
      current: code,
      original: 'gw-win'
    })
    expect(component.channelOptions.value.map((option) => option.value)).toEqual([code, 'gw-win'])
    component.selectChannel('gw-win')
    expect(mocks.warning.mock.lastCall[0].content).toContain('恢复原渠道 gw-win')
    expect(mocks.warning.mock.lastCall[0].content).toContain('共用此安装目录')
    await mocks.warning.mock.lastCall[0].onPositiveClick()
    expect(component.status.value.channel).toEqual({ state: 'available', current: 'gw-win' })
  }
)

it('shows an existing channel once and ignores selections that have no effect', async () => {
  mocks.post.mockResolvedValueOnce({
    data: { channel: { state: 'available', current: 'yxmrfz2' } }
  })
  const component = MumuAdSettings.setup({ disabled: false }, { expose: () => {} })
  await component.run('status')
  expect(component.channelOptions.value.map((option) => option.value)).toEqual([
    'yxmrfz2',
    'yx-yys'
  ])
  component.selectChannel('yxmrfz2')
  component.selectChannel('unrecognized')
  expect(mocks.warning).not.toHaveBeenCalled()
  expect(mocks.post).toHaveBeenCalledTimes(1)
})

it('names all telemetry domains before requesting approval and preserves the message setting', async () => {
  const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
  mocks.post.mockImplementation((...args) => client.post(...args))
  const component = MumuAdSettings.setup({ disabled: false }, { expose: () => {} })
  const telemetry = component.items.find((entry) => entry.key === 'telemetry')
  await component.run('apply_messages')
  component.confirm(telemetry)
  const prompt = mocks.warning.mock.lastCall[0]
  const content = await renderToString(prompt.content())
  for (const domain of [
    'report.mumu.nie.netease.com',
    'shence-api.mumu.163.com',
    'sentry.netease.com'
  ]) {
    expect(content).toContain(`<li>${domain}</li>`)
  }
  expect(content).toContain('其他网易软件')
  expect(content).toContain('管理员授权')
  expect(mocks.post).toHaveBeenCalledTimes(1)
  await prompt.onPositiveClick()
  expect(component.status.value.telemetry.state).toBe('applied')
  component.confirm(telemetry)
  expect(await renderToString(mocks.warning.mock.lastCall[0].content())).toContain('管理员授权')
  await mocks.warning.mock.lastCall[0].onPositiveClick()
  expect(component.status.value.messages.state).toBe('applied')
  expect(component.status.value.telemetry.state).toBe('available')
})

it('uses the manager bridge exclusively and rechecks the lock before confirming', async () => {
  const operate = vi.fn().mockResolvedValueOnce({ startup: { state: 'available' } })
  const props = { operate, disabled: false }
  const component = MumuAdSettings.setup(props, { expose() {} })
  await component.run('status')
  component.confirm(component.items[0])
  props.disabled = true
  await mocks.warning.mock.lastCall[0].onPositiveClick()
  expect(operate).toHaveBeenCalledTimes(1)
  props.disabled = false
  operate.mockRejectedValueOnce(new Error('请先停止管理器中的实例并退出 MuMu。'))
  component.confirm(component.items[0])
  await mocks.warning.mock.lastCall[0].onPositiveClick()
  expect(operate).toHaveBeenLastCalledWith('apply_startup')
  expect(component.error.value).toContain('请先停止')
  expect(component.status.value).toBeNull()
  expect(mocks.post).not.toHaveBeenCalled()
})

it('blocks writes while running and invalidates stale results after cancellation', async () => {
  const props = { disabled: true }
  const component = MumuAdSettings.setup(props, { expose: () => {} })
  await component.run('apply_startup')
  expect(mocks.post).not.toHaveBeenCalled()
  props.disabled = false
  mocks.post.mockResolvedValueOnce({ data: { messages: { state: 'available' } } })
  await component.run('status')
  mocks.post.mockRejectedValueOnce({ response: { data: { message: '已取消管理员授权' } } })
  await Promise.all([component.run('apply_messages'), component.run('apply_messages')])
  expect(mocks.post).toHaveBeenCalledTimes(2)
  expect(component.status.value).toBeNull()
  expect(component.error.value).toBe('已取消管理员授权')
})

it('limits settings search to directly opened Windows MuMu instances', () => {
  const config = { runtime_platform: 'windows', device_profile: { preset_id: 'windows.mumu12' } }
  const links = (extra = {}, relay = false) =>
    searchConfiguration('去广告', configurationContext({ ...config, ...extra }, { relay })).map(
      (item) => item.to
    )
  vi.stubGlobal('location', { hostname: '127.0.0.1' })
  expect(links()).toContain('/settings/device#mumu-ads')
  for (const word of [
    '消息中心',
    '消息推送',
    '通知气泡',
    '遥测',
    '数据上报',
    '自动更新',
    '防火墙',
    '发行渠道',
    '模拟器渠道',
    '明日方舟',
    '阴阳师'
  ]) {
    expect(
      searchConfiguration(word, configurationContext(config, {})).map((item) => item.to)
    ).toContain('/settings/device#mumu-ads')
  }
  expect(links({ manager_owned_device: true })).toEqual([])
  expect(links({ runtime_platform: 'android' })).toEqual([])
  expect(links({}, true)).toEqual([])
  vi.stubGlobal('location', { hostname: 'other.example' })
  expect(links()).toEqual([])
})
