import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import NetworkSection from './NetworkSection.vue'
import UpdatesSection from './UpdatesSection.vue'
import MaaSection from './MaaSection.vue'
import DataSection from './DataSection.vue'
import RunSection from './RunSection.vue'

const state = vi.hoisted(() => ({ config: null, mower: null }))
vi.mock('@/stores/config', () => ({ useConfigStore: () => state.config }))
vi.mock('@/stores/mower', () => ({ useMowerStore: () => state.mower }))
vi.mock('pinia', async () => ({ storeToRefs: (await import('vue')).toRefs }))
vi.mock('naive-ui', async () => {
  const { h } = await import('vue')
  const wrapper = {
    inheritAttrs: false,
    props: ['title', 'value'],
    setup:
      (props, { attrs, slots }) =>
      () =>
        h('div', { 'aria-label': attrs['aria-label'] }, [
          props.title,
          slots.label?.(),
          slots.default?.()
        ])
  }
  const names = [
    'NAlert',
    'NButton',
    'NIcon',
    'NInput',
    'NSelect',
    'NSpace',
    'NSwitch',
    'NTabs',
    'NTab'
  ]
  return Object.fromEntries(names.map((key) => [key, wrapper]))
})
const { stub } = vi.hoisted(() => ({
  stub: (text) => ({ default: { setup: () => () => text } })
}))
vi.mock('@/components/SoftwareUpdate.vue', () => stub('Mower 软件更新'))
vi.mock('@/components/ResourceUpdate.vue', () => stub('Mower 资源更新'))
vi.mock('@/components/MaaUpdates.vue', () => stub('MAA 本体与资源更新'))
vi.mock('@/components/MaaBasic.vue', () => stub('MAA 位置与连接'))
vi.mock('@/components/NetworkSettings.vue', () => stub('网络设置'))
vi.mock('@/components/RelaySettings.vue', () => stub('远程访问（中转）'))
vi.mock('@/components/WebAccessSettings.vue', () => stub('访问端口与 Token'))
vi.mock('@/components/ConfigBackup.vue', () => stub('完整备份与恢复'))
vi.mock('@/components/ConfigProfilesSettings.vue', () => stub('档案导入与导出'))
vi.mock('@/components/ProcessControl.vue', () => ({
  default: { props: ['resumeOnly'], setup: (props) => () => `进程操作 ${props.resumeOnly}` }
}))
vi.mock('@/components/DepotHistorySettings.vue', () => stub('仓库历史'))
vi.mock('@/components/IncomeSettings.vue', () => stub('材料价值与基报收益'))
vi.mock('@/components/MowerInputNumber.vue', () => stub(''))
vi.mock('@/components/HelpText.vue', () => stub(''))

const relayPage = () =>
  vi.stubGlobal('window', { location: new URL('https://trial.free.mower.work:58000/') })

beforeEach(() => {
  state.config = reactive({
    manager_owned_device: false,
    extra_settings_visible: false,
    web_access_editable: true,
    runtime_platform: 'windows',
    screenshot: 1,
    screenshot_archive_limit_mb: 5120,
    manager_inherited_settings: [],
    start_automatically: false,
    maa_gap: 3,
    simulator: { name: 'MuMu12' },
    exit_game_when_idle: false,
    return_home_when_idle: false,
    close_simulator_when_idle: false,
    fix_mumu12_adb_disconnect: false,
    device_profile: { preset_id: 'windows.mumu12' }
  })
  state.mower = reactive({ updates_enabled: true, running: false })
})

afterEach(() => vi.unstubAllGlobals())

async function render(component) {
  const app = createSSRApp(component)
  app.provide('mobile', false)
  return renderToString(app)
}

describe('network and remote access category', () => {
  it.each([
    [false, true],
    [true, false]
  ])(
    'shows access settings when the instance edits them (managed=%s)',
    async (managed, visible) => {
      state.config.manager_owned_device = managed
      state.config.web_access_editable = visible
      const html = await render(NetworkSection)
      expect(html.includes('访问端口与 Token')).toBe(visible)
      expect(html.includes('远程访问（中转）')).toBe(visible)
      expect(html.includes('网络设置')).toBe(!managed)
    }
  )

  it('keeps the access editor on a relay page without offering relay setup', async () => {
    relayPage()
    const html = await render(NetworkSection)
    expect(html).toContain('访问端口与 Token')
    expect(html).not.toContain('远程访问（中转）')
  })
})

describe('updates category', () => {
  it('orders Mower and resource updates and leaves MAA updates to the MAA category', async () => {
    const html = await render(UpdatesSection)
    expect(html.indexOf('Mower 软件更新')).toBeLessThan(html.indexOf('Mower 资源更新'))
    expect(html).toContain('id="resource-update"')
    expect(html).not.toContain('id="maa-update"')
  })
})

describe('MAA category', () => {
  it('places MAA updates after the MAA connection settings', async () => {
    const html = await render(MaaSection)
    expect(html.indexOf('MAA 位置与连接')).toBeLessThan(html.indexOf('id="maa-update"'))
    expect(html).not.toContain('settings-note--managed')
  })

  it.each([
    ['a manager-launched instance', { manager_owned_device: true }, false, '多开管理器'],
    ['a relay page', {}, true, '远程访问'],
    ['a host that cannot update', {}, false, '当前运行方式不支持更新 MAA。']
  ])('names why MAA cannot be updated from %s', async (_, config, relay, note) => {
    Object.assign(state.config, config)
    if (relay) relayPage()
    else if (!config.manager_owned_device) state.mower.updates_enabled = false
    const html = await render(MaaSection)
    expect(html).toContain('MAA 位置与连接')
    expect(html).toContain('id="maa-update"')
    expect(html).toContain('settings-note--managed')
    expect(html).toContain(note)
    expect(html).not.toContain('MAA 本体与资源更新')
  })
})

describe('data and backup category', () => {
  it.each([true, false])(
    'shows backup and storage to a managed instance only when allowed (allowed=%s)',
    async (allowed) => {
      state.config.manager_owned_device = true
      state.config.extra_settings_visible = allowed
      const html = await render(DataSection)
      expect(html).toContain('档案导入与导出')
      expect(html.includes('完整备份与恢复')).toBe(allowed)
      expect(html.includes('id="storage"')).toBe(allowed)
      expect(html.includes('仓库历史')).toBe(allowed)
    }
  )

  it('keeps archive limits but not screenshot retention in the Android application', async () => {
    state.config.runtime_platform = 'android'
    const html = await render(DataSection)
    expect(html).not.toContain('截图保存时间')
    expect(html).toContain('报错归档空间上限')
  })

  it('explains what happens when everyday screenshots are not kept', async () => {
    state.config.screenshot = 0
    expect(await render(DataSection)).toContain('日常截图不写盘')
    state.config.screenshot = 0.05
    expect(await render(DataSection)).toContain('实际保存时间按 5 分钟计算')
  })
})

describe('run category', () => {
  it('offers start, rhythm, idle action and process controls to a directly launched instance', async () => {
    const html = await render(RunSection)
    for (const label of ['启动后自动开始任务', '日常任务间隔', '任务结束后', '进程操作 false']) {
      expect(html).toContain(label)
    }
    for (const anchor of ['start', 'rhythm', 'idle']) {
      expect(html.match(new RegExp(`id="${anchor}"`, 'g'))).toHaveLength(1)
    }
    expect(html).toContain('MAA 日常、刷理智、活动商店兑换、仓库扫描和制造站补货')
    // 说明当前选择带来的结果。
    const description = html.match(
      /<select[^>]*aria-label="任务结束后"[^>]*aria-describedby="([^"]+)"/
    )
    expect(description).toBeTruthy()
    expect(html.replace(/<!--.*?-->/g, '')).toMatch(
      new RegExp(`id="${description[1]}"[^>]*>保持当前画面，等待下一项任务。`)
    )
    expect(html).not.toContain('关闭 MuMu 12 时断开该实例的 ADB 连接')
    state.config.close_simulator_when_idle = true
    const closing = await render(RunSection)
    expect(closing).toContain('关闭模拟器以释放资源，下一项任务开始前重新启动。')
    expect(closing).toContain('关闭 MuMu 12 时断开该实例的 ADB 连接')
  })

  it('explains that the home action returns to the device desktop even for short breaks', async () => {
    state.config.return_home_when_idle = true
    const html = await render(RunSection)
    expect(html).toContain('返回设备桌面')
    expect(html).toContain('即使空闲不足 5 分钟')
  })

  it('keeps the launch confirmation and normal exit rules visible for AVDs', async () => {
    state.config.device_profile.preset_id = 'macos.avd'
    state.config.simulator.name = 'AVD'
    state.config.close_simulator_when_idle = true
    const html = await render(RunSection)
    expect(html).toContain('仅关闭由 Mower 启动的 AVD，再次启动时需确认')
    expect(html).toContain('正常退出 Mower 时，AVD 仍会运行')
    expect(html).not.toContain('关闭 MuMu 12')
  })

  it('keeps only the daily interval and continuation for a managed instance', async () => {
    state.config.manager_owned_device = true
    const html = await render(RunSection)
    expect(html).toContain('自动启动任务和空闲操作由多开管理器统一设置。')
    expect(html).toContain('日常任务间隔')
    expect(html).toContain('id="rhythm"')
    expect(html).not.toMatch(/id="(?:start|idle)"/)
    expect(html).not.toContain('任务结束后')
    expect(html).not.toContain('启动后自动开始任务')
    expect(html).toContain('进程操作 true')
  })

  it('omits process operations on a relay page and in the Android application', async () => {
    relayPage()
    expect(await render(RunSection)).not.toContain('进程操作')
    vi.unstubAllGlobals()
    state.config.runtime_platform = 'android'
    const html = await render(RunSection)
    expect(html).not.toContain('进程操作')
    expect(html).not.toContain('任务结束后')
  })
})
