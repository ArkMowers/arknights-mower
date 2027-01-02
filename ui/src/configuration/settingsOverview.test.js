import { describe, expect, it } from 'vitest'
import { configurationContext } from './catalog'
import { sectionSummary, settingsAttention } from './settingsOverview'

const direct = configurationContext({ runtime_platform: 'win32' }, { updatesEnabled: true })
const managed = configurationContext(
  { runtime_platform: 'win32', manager_owned_device: true },
  { updatesEnabled: true }
)
const android = configurationContext({ runtime_platform: 'android' }, { updatesEnabled: true })

// 只开启由 MAA 执行的信用作战，其余任务关闭，便于判断“需要 MAA”的提示。
function config(overrides = {}) {
  return {
    device_profile: {
      preset_id: 'windows.mumu12',
      instance_name: 'MuMu 0',
      last_serial: '127.0.0.1:16384'
    },
    maa_path: 'D:/MAA',
    maa_conn_preset: 'MuMuEmulator12',
    maa_touch_option: 'maatouch',
    maa_credit_fight: false,
    stage_plan_enable: false,
    maa_mall_enable: false,
    maa_rg_enable: 0,
    skland_enable: false,
    maa_depot_enable: false,
    skland_info: [],
    mail_enable: false,
    account: '',
    pass_code: '',
    custom_smtp_server: { enable: false },
    recipient: [],
    notification_level: 'WARNING',
    maa_gap: 3,
    start_automatically: false,
    theme: 'light',
    webview: { scale: 1, port: 58000, token: '' },
    screenshot: 1,
    screenshot_interval: 500,
    waiting_scene_network_adaptive: false,
    ...overrides
  }
}

describe('settings overview', () => {
  it('网络摘要只显示已保存的 Token 状态和端口', () => {
    const current = config({ webview: { token: 'synthetic-token', port: 58001 } })
    expect(sectionSummary('network', current, direct).lines).toEqual(['已设置 Token · 端口 58001'])
    expect(sectionSummary('network', config(), direct).lines).toEqual(['未设置 Token'])
  })

  it('describes a ready instance in plain words', () => {
    const current = config({ start_automatically: true, close_simulator_when_idle: true })
    expect(sectionSummary('device', current, direct)).toEqual({
      tone: 'ok',
      lines: ['MuMu 12', '实例 MuMu 0 · 127.0.0.1:16384']
    })
    expect(sectionSummary('intervals', current, direct)).toEqual({
      tone: 'ok',
      lines: ['日常任务间隔 3 小时', '自动开始任务 · 空闲时关闭模拟器']
    })
    expect(sectionSummary('mower-notifications', current, direct)).toEqual({
      tone: 'off',
      lines: ['邮件提醒未开启']
    })
    expect(sectionSummary('mower-interface', current, direct).lines).toEqual(['亮色 · 缩放 100%'])
    expect(sectionSummary('mower-data', current, direct, { profileName: '主账号' }).lines).toEqual([
      '当前档案：主账号',
      '截图保留 1 小时'
    ])
    expect(settingsAttention(current, direct)).toEqual([])
  })

  it('shows the selected MuMu app connection even for the original app', () => {
    const current = config({ device_profile: { mumu_app_index: 0 } })
    for (const context of [direct, managed]) {
      expect(sectionSummary('maa', current, context).lines[0]).toContain('所选 MuMu 应用')
    }
  })

  it('describes the manual bridge without showing the inactive touch choice', () => {
    const current = config({ maa_conn_preset: 'MowerBridge' })
    for (const context of [direct, managed]) {
      const summary = sectionSummary('maa', current, context).lines.join(' ')
      expect(summary).toContain('沿用设备的截图和触控方式')
      expect(summary).not.toContain('maatouch')
    }
    expect(sectionSummary('maa', current, android).lines.join(' ')).not.toContain('MowerBridge')
  })

  it('names the device desktop in the idle action summary', () => {
    const current = config({ return_home_when_idle: true })
    expect(sectionSummary('intervals', current, direct).lines[1]).toContain('空闲时返回设备桌面')
  })

  it('lists what keeps tasks from running, with a direct way to fix each one', () => {
    const current = config({
      device_profile: null,
      maa_path: '',
      maa_credit_fight: true,
      skland_enable: true,
      mail_enable: true,
      account: 'someone@example.com'
    })
    const attention = settingsAttention(current, direct)
    expect(attention.map((item) => item.section)).toEqual([
      'device',
      'maa',
      'accounts',
      'mower-notifications'
    ])
    expect(attention[1].text).toContain('信用作战')
    expect(attention.map((item) => item.action.to)).toEqual([
      '/settings/device#target',
      '/settings/maa#maa-connection',
      '/settings/accounts#skland-accounts',
      '/settings/notifications#sender'
    ])
    expect(sectionSummary('device', current, direct).tone).toBe('attention')
    expect(sectionSummary('maa', current, direct).tone).toBe('attention')
    expect(sectionSummary('accounts', current, direct).tone).toBe('attention')
    expect(sectionSummary('mower-notifications', current, direct).tone).toBe('attention')
  })

  it('treats an unused MAA directory as optional rather than a problem', () => {
    const current = config({ maa_path: '' })
    expect(sectionSummary('maa', current, direct).tone).toBe('off')
    expect(settingsAttention(current, direct)).toEqual([])
  })

  it('links each Skland problem to the page where it can be fixed', () => {
    const current = config({
      maa_depot_enable: true,
      skland_enable: true,
      skland_info: [
        { account: '', password: '' },
        { account: 'second', password: 'example' }
      ]
    })
    expect(settingsAttention(current, direct)).toEqual([
      {
        section: 'accounts',
        text: '森空岛签到需要补全配置。请为已填写手机号和密码的账号选择签到区服。',
        action: { label: '设置签到区服', to: '/tasks/skland' }
      },
      {
        section: 'accounts',
        text: '仓库物品混合读取需要补全配置。请填写第一个森空岛账号的手机号和密码。',
        action: { label: '设置账号', to: '/settings/accounts#skland-accounts' }
      }
    ])
    expect(sectionSummary('accounts', current, direct)).toMatchObject({
      tone: 'attention',
      lines: ['森空岛签到需要补全配置', '森空岛 2 个账号', '未配置 AI 模型']
    })
  })

  it('names the owner of settings that another host manages', () => {
    const current = config({ device_profile: null, maa_path: '', maa_credit_fight: true })
    expect(settingsAttention(current, managed)).toEqual([])
    expect(sectionSummary('device', current, managed)).toMatchObject({
      tone: 'managed',
      lines: ['由多开管理器配置']
    })
    expect(sectionSummary('maa', current, android).tone).toBe('managed')
    expect(sectionSummary('mower-updates', current, managed).lines).toEqual(['由多开管理器管理'])
    expect(sectionSummary('intervals', current, managed).lines).toEqual([
      '日常任务间隔 3 小时',
      '启动与空闲动作由多开管理器管理'
    ])
  })

  it('reports a recipient count instead of addresses and explains screenshot retention', () => {
    const current = config({
      mail_enable: true,
      account: 'someone@example.com',
      pass_code: 'code',
      recipient: ['a@example.com', 'b@example.com'],
      screenshot: 0
    })
    expect(sectionSummary('mower-notifications', current, direct)).toEqual({
      tone: 'ok',
      lines: ['发送给 2 位收件人', '只接收警告和错误']
    })
    // 没有收件人时邮件发送到发件邮箱。
    expect(sectionSummary('mower-notifications', { ...current, recipient: [] }, direct)).toEqual({
      tone: 'ok',
      lines: ['发送到发件邮箱', '只接收警告和错误']
    })
    expect(sectionSummary('mower-data', current, direct).lines).toContain('日常截图不保存')
  })

  it('describes Mower and resource updates without MAA, whose updates live in the MAA category', () => {
    const current = config({ maa_auto_update: true, maa_auto_check_update: true })
    expect(sectionSummary('mower-updates', current, direct)).toEqual({
      tone: 'ok',
      lines: ['Mower 与游戏资源']
    })
    expect(
      sectionSummary('mower-updates', current, direct, { resourceVersion: '25-11-27' }).lines
    ).toEqual(['资源 25-11-27'])
  })
})
