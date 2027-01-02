// 设置分类的现状：每个分类用一两行说明它现在的状态，并找出会让任务无法执行的问题。
// 只读取已有配置，不发请求、不写配置；设置的分类导航据此写出每个分类的现状并标出需要处理的分类。
import { presetLabels } from '@/utils/deviceSettings'
import {
  configurationTasks,
  findTask,
  sectionAvailability,
  settingsAnchorLocation
} from './catalog'
import { readinessIssues, taskIssues, taskState, taskUsesMaa } from './taskState'

const text = (value) => String(value ?? '').trim()

function formatHours(value) {
  const hours = Number(value)
  if (!Number.isFinite(hours) || hours <= 0) return '未设置'
  return `${Number(hours.toFixed(2))} 小时`
}

function recipients(config) {
  const list = Array.isArray(config.recipient)
    ? config.recipient
    : text(config.recipient).split(/[,;，；\s]+/)
  return list.map(text).filter(Boolean)
}

// 已启用且由 MAA 执行的任务。
function enabledMaaTasks(config) {
  return configurationTasks.filter(
    (task) => taskState(config, task.id)?.enabled && taskUsesMaa(config, task.id)
  )
}

function mailIncomplete(config) {
  if (!config.mail_enable) return false
  if (!text(config.account) || !text(config.pass_code)) return true
  return Boolean(config.custom_smtp_server?.enable && !text(config.custom_smtp_server?.server))
}

function sklandAttention(config, context) {
  return ['skland', 'depot'].flatMap((taskId) => {
    const task = findTask(taskId)
    return taskIssues(config, taskId, context)
      .filter(({ id }) => id === 'skland-account' || id === 'skland-servers')
      .map((issue) => ({
        section: 'accounts',
        text: `${task.title}需要补全配置。${issue.text}。`,
        action:
          issue.id === 'skland-servers'
            ? { label: '设置签到区服', to: task.to }
            : { label: '设置账号', to: settingsAnchorLocation('accounts', 'skland-accounts') }
      }))
  })
}

// 会让任务无法执行或提醒发不出去的问题，按处理顺序排列。
export function settingsAttention(config, context = {}) {
  const items = readinessIssues(config, context).map((issue) => ({
    section: 'device',
    text: issue.text,
    action: issue.action
  }))
  if (!context.managed && !context.android && !text(config.maa_path)) {
    const tasks = enabledMaaTasks(config)
    if (tasks.length)
      items.push({
        section: 'maa',
        text: `未设置 MAA 目录，${tasks.map((task) => task.title).join('、')}无法执行。`,
        action: { label: '设置 MAA', to: settingsAnchorLocation('maa', 'maa-connection') }
      })
  }
  items.push(...sklandAttention(config, context))
  if (mailIncomplete(config))
    items.push({
      section: 'mower-notifications',
      text: '发件邮箱配置不完整，无法发送邮件提醒。',
      action: { label: '完善邮箱', to: settingsAnchorLocation('mower-notifications', 'sender') }
    })
  return items
}

const themeLabels = { light: '亮色', dark: '暗色', system: '跟随系统' }
const levelLabels = { INFO: '接收全部通知', WARNING: '只接收警告和错误', ERROR: '只接收错误' }
const aiLabels = {
  deepseek: 'DeepSeek',
  'custom-local': '本地模型',
  'custom-online': '在线模型'
}

function idleLabel(config) {
  const lifecycle = config.device_profile?.preset_id !== 'manual.physical'
  if (config.close_simulator_when_idle && lifecycle) return '空闲时关闭模拟器'
  if (config.exit_game_when_idle) return '空闲时退出游戏'
  if (config.return_home_when_idle) return '空闲时返回设备桌面'
  return '空闲时保持游戏画面'
}

function deviceSummary(config, context) {
  const profile = config.device_profile ?? {}
  const target = [
    profile.instance_name || profile.instance_id
      ? `实例 ${profile.instance_name || profile.instance_id}`
      : '',
    profile.last_serial
  ]
    .filter(Boolean)
    .join(' · ')
  if (context.android)
    return {
      tone: 'managed',
      lines: [
        '设备连接由 Android 应用管理',
        config.package_type === 'bilibili' ? '服务器：Bilibili 服' : '服务器：官服'
      ]
    }
  if (context.managed)
    return {
      tone: 'managed',
      lines: [
        '由多开管理器配置',
        [presetLabels[profile.preset_id], target].filter(Boolean).join(' · ')
      ]
    }
  if (!profile.preset_id) return { tone: 'attention', lines: ['未选择模拟器或设备'] }
  return {
    tone: 'ok',
    lines: [presetLabels[profile.preset_id] || profile.preset_id, target || '暂无连接记录']
  }
}

function maaSummary(config, context) {
  const theme =
    config.maa_restore_theme_enable && text(config.maa_restore_theme)
      ? `日常结束后恢复主题“${text(config.maa_restore_theme)}”`
      : ''
  if (context.android) return { tone: 'managed', lines: ['MAA 由 Android 应用管理', theme] }
  if (config.device_profile?.mumu_app_index != null && (context.managed || text(config.maa_path)))
    return { tone: 'managed', lines: ['MAA 连接所选 MuMu 应用', theme] }
  if (config.maa_conn_preset === 'MowerBridge' && (context.managed || text(config.maa_path)))
    return {
      tone: context.managed ? 'managed' : 'ok',
      lines: ['MAA 沿用设备的截图和触控方式', theme]
    }
  if (context.managed) return { tone: 'managed', lines: ['MAA 连接由多开管理器配置', theme] }
  if (!text(config.maa_path))
    return enabledMaaTasks(config).length
      ? { tone: 'attention', lines: ['未设置 MAA 目录', '已启用的任务需要 MAA'] }
      : { tone: 'off', lines: ['未设置 MAA 目录', '当前任务无需 MAA'] }
  return {
    tone: 'ok',
    lines: [
      text(config.maa_path),
      theme ||
        [
          config.maa_conn_preset ? `连接配置 ${config.maa_conn_preset}` : '',
          config.maa_touch_option ? `触控 ${config.maa_touch_option}` : ''
        ]
          .filter(Boolean)
          .join(' · ')
    ]
  }
}

function runSummary(config, context) {
  const gap = Number(config.maa_gap)
  const rhythm =
    Number.isFinite(gap) && gap > 0 ? `日常任务间隔 ${formatHours(gap)}` : '日常任务间隔未设置'
  if (context.managed) return { tone: 'ok', lines: [rhythm, '启动与空闲动作由多开管理器管理'] }
  return {
    tone: 'ok',
    lines: [
      rhythm,
      [
        config.start_automatically ? '自动开始任务' : '手动开始任务',
        context.android ? '' : idleLabel(config)
      ]
        .filter(Boolean)
        .join(' · ')
    ]
  }
}

function notificationSummary(config) {
  if (!config.mail_enable) return { tone: 'off', lines: ['邮件提醒未开启'] }
  if (mailIncomplete(config)) return { tone: 'attention', lines: ['发件邮箱配置不完整'] }
  const count = recipients(config).length
  return {
    tone: 'ok',
    lines: [
      count ? `发送给 ${count} 位收件人` : '发送到发件邮箱',
      levelLabels[config.notification_level] || ''
    ]
  }
}

function accountSummary(config, context) {
  const accounts = Array.isArray(config.skland_info) ? config.skland_info.length : 0
  const lines = [
    accounts ? `森空岛 ${accounts} 个账号` : '未添加森空岛账号',
    config.ai_type ? `AI 模型：${aiLabels[config.ai_type] || config.ai_type}` : '未配置 AI 模型'
  ]
  // 需要处理时第一行写出问题，例如“森空岛签到需要补全配置”。
  const issue = sklandAttention(config, context)[0]
  if (issue) return { tone: 'attention', lines: [issue.text.split('。')[0], ...lines] }
  return { tone: accounts || config.ai_type ? 'ok' : 'off', lines }
}

function networkSummary(config, context) {
  const access = text(config.webview?.token)
    ? `已设置 Token · 端口 ${config.webview?.port || '自动分配'}`
    : '未设置 Token'
  if (!context.extraVisible && !context.webAccessEditable)
    return { tone: 'managed', lines: ['由多开管理器统一管理'] }
  return { tone: 'ok', lines: [access, context.relay ? '当前页面通过中转打开' : ''] }
}

function interfaceSummary(config, context) {
  const scale = Math.round(Number(config.webview?.scale ?? 1) * 100)
  return {
    tone: 'ok',
    lines: [
      [context.android ? '' : themeLabels[config.theme] || '', `缩放 ${scale}%`]
        .filter(Boolean)
        .join(' · ')
    ]
  }
}

// MAA 的更新在“MAA”分类中，这张卡片只说明 Mower 与资源。
function updateSummary(config, context, extras) {
  const availability = sectionAvailability('mower-updates', context)
  if (!availability.editable)
    return {
      tone: 'managed',
      lines: [
        context.relay
          ? '远程访问时不可用'
          : context.managed
            ? '由多开管理器管理'
            : '当前运行方式不支持'
      ]
    }
  return {
    tone: 'ok',
    lines: [extras.resourceVersion ? `资源 ${extras.resourceVersion}` : 'Mower 与游戏资源']
  }
}

function screenshotRetention(value) {
  const hours = Number(value)
  if (hours === 0) return '日常截图不保存'
  return Number.isFinite(hours) && hours > 0 ? `截图保留 ${formatHours(hours)}` : ''
}

function dataSummary(config, context, extras) {
  return {
    tone: 'ok',
    lines: [
      extras.profileName ? `当前档案：${extras.profileName}` : '档案、备份与磁盘占用',
      context.extraVisible && !context.android ? screenshotRetention(config.screenshot) : ''
    ]
  }
}

function advancedSummary(config, context) {
  const adaptive = config.waiting_scene_network_adaptive ? '等待场景网络自适应已开启' : ''
  if (context.managed)
    return { tone: 'managed', lines: ['截图与等待参数由多开管理器设置', adaptive] }
  return {
    tone: 'ok',
    lines: [
      `截图最短间隔 ${Number(config.screenshot_interval) || 0} 毫秒`,
      adaptive || '通常保持默认'
    ]
  }
}

const summaries = {
  device: deviceSummary,
  maa: maaSummary,
  intervals: runSummary,
  'mower-notifications': notificationSummary,
  accounts: accountSummary,
  network: networkSummary,
  'mower-interface': interfaceSummary,
  'mower-updates': updateSummary,
  'mower-data': dataSummary,
  runtime: advancedSummary
}

// tone：ok 已就绪，attention 需要处理，off 未使用，managed 由其他宿主管理。
export function sectionSummary(id, config, context = {}, extras = {}) {
  const summary = summaries[id]?.(config ?? {}, context, extras) ?? { tone: 'ok', lines: [] }
  return { ...summary, lines: summary.lines.filter(Boolean) }
}
