// 任务的开关、执行节奏、状态摘要与前置条件。任务导航、任务详情、设置概览和侧栏快捷入口
// 共用这些判断；读写的都是已有配置字段，不新增持久化开关。
import { findTask, settingsAnchorLocation } from './catalog'
import { matchCreditShopPreset } from './creditShop'
import { formatStageLabel, getGameWeekdayIndex } from '@/utils/maa_weekly_plan'
import { awardFields, maaRewards } from './maaRewards'

export const maaRewardFields = maaRewards.map(({ key }) => key)

export const longTaskTypes = [
  { label: '集成战略 (MAA)', value: 'rogue', maa: true },
  { label: '自动战斗／作业 (MAA)', value: 'copilot', maa: true },
  { label: '悖论模拟 (MAA)', value: 'paradox', maa: true },
  { label: '保全派驻 (MAA)', value: 'sss', maa: true },
  { label: '生息演算 (MAA)', value: 'rcl', maa: true },
  { label: '生息演算', value: 'ra' },
  { label: '隐秘战线', value: 'sf' },
  { label: '卫戍协议 · 个人极速模拟', value: 'garrison' }
]

export const squadNames = ['', '第一编队', '第二编队', '第三编队', '第四编队']

export const sklandGames = [
  {
    id: 'arknights',
    title: '明日方舟',
    flag: 'arknights_isCheck',
    servers: [
      { key: 'sign_in_official', label: '官服' },
      { key: 'sign_in_bilibili', label: 'B服' }
    ]
  },
  {
    id: 'endfield',
    title: '终末地',
    flag: 'endfield_isCheck',
    servers: [
      { key: 'sign_in_endfield_official', label: '官服' },
      { key: 'sign_in_endfield_bilibili', label: 'B服' }
    ]
  }
]

export function sklandServerSelected(account, game, key) {
  return Boolean(account?.[game.flag] && account[key])
}

export function hasSklandCredentials(account) {
  return Boolean(account?.account?.trim() && account.password?.trim())
}

function hasSklandSignInServer(account) {
  return sklandGames.some((game) =>
    game.servers.some(({ key }) => sklandServerSelected(account, game, key))
  )
}

const DAY = 1440
const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]

export function getMaaRewardSelection(config) {
  const count = awardFields.filter((key) => Boolean(config[key])).length
  return {
    count,
    checked: count === awardFields.length,
    indeterminate: count > 0 && count < awardFields.length
  }
}

function workshopEntries(config) {
  const entries = config.workshop_manual_settings ?? config.workshop_settings
  return Array.isArray(entries) ? entries : []
}

const validTime = (value) =>
  typeof value === 'string' && /^(?:[01]?[0-9]|2[0-3]):[0-5][0-9]$/.test(value)

function clockMinutes(time) {
  const [hour, minute] = time.split(':').map(Number)
  return hour * 60 + minute
}

export function formatClock(minutes) {
  const value = ((minutes % DAY) + DAY) % DAY
  return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, '0')}`
}

// 空闲长任务实际使用的执行时段。保存过周计划时使用周计划；旧配置的每日时段按每天执行解释，
// 与长任务编辑器显示的内容一致。
export function effectiveLongTaskWindows(config) {
  const saved = config.maa_long_task_weekly_windows
  if (Array.isArray(saved)) return saved
  const extra = Array.isArray(config.maa_long_task_extra_windows)
    ? config.maa_long_task_extra_windows
    : []
  const daily = [{ start: config.maa_rg_sleep_max, end: config.maa_rg_sleep_min }, ...extra].filter(
    ({ start, end }) => validTime(start) && validTime(end)
  )
  if (!daily.length) daily.push({ start: '0:00', end: '0:00' })
  return daily.map((window) => ({ ...window, weekdays: EVERY_DAY.slice() }))
}

// 某一天（0 为周一）中长任务占用的时间段，单位为分钟；包括前一天跨过零点延续到今天的部分。
// 起止相同表示全天，停止早于开始表示运行到次日；row 是时段在列表中的位置。
export function longTaskDaySegments(windows, day, defaultType) {
  const previous = (day + 6) % 7
  const segments = []
  for (const [row, window] of (windows ?? []).entries()) {
    if (!validTime(window?.start) || !validTime(window?.end)) continue
    const days = Array.isArray(window.weekdays) ? window.weekdays : []
    const start = clockMinutes(window.start)
    const end = clockMinutes(window.end)
    const kind = window.task_type && window.task_type !== 'default' ? window.task_type : defaultType
    if (days.includes(day)) {
      if (start === end) segments.push({ start: 0, end: DAY, kind, row })
      else segments.push({ start, end: end > start ? end : DAY, kind, row })
    }
    if (days.includes(previous) && end < start && end > 0)
      segments.push({ start: 0, end, kind, row })
  }
  return segments.sort((a, b) => a.start - b.start)
}

function longTaskLabel(type) {
  return longTaskTypes.find((item) => item.value === type)?.label ?? ''
}

function scheduledLongTaskWindows(config) {
  return effectiveLongTaskWindows(config).filter(
    (window) => window?.weekdays?.length && validTime(window.start) && validTime(window.end)
  )
}

function activeLongTaskTypes(config) {
  const types = new Set()
  for (const window of scheduledLongTaskWindows(config)) {
    const type = window.task_type && window.task_type !== 'default' ? window.task_type : null
    types.add(type ?? config.maa_long_task_type)
  }
  return [...types].filter(Boolean)
}

function longTaskWindowText(config) {
  const active = scheduledLongTaskWindows(config)
  if (!active.length) return '未选执行时段'
  if (active.length === 1) {
    const [window] = active
    const everyDay = window.weekdays.length === 7
    const days = everyDay ? '每天' : `每周 ${window.weekdays.length} 天`
    const start = clockMinutes(window.start)
    const end = clockMinutes(window.end)
    if (start === end) return everyDay ? '全天' : `${days} · 全天`
    const range = `${formatClock(start)}–${end < start ? '次日 ' : ''}${formatClock(end)}`
    return everyDay ? `${days} ${range}` : `${days} · ${range}`
  }
  return `${active.length} 个时段`
}

function isEnabled(config, task) {
  if (task.enable === 'always') return true
  if (task.enable === 'entries') return workshopEntries(config).some((entry) => entry?.enabled)
  if (task.enable === 'rewards') return getMaaRewardSelection(config).count > 0
  if (task.enable === 'event-shop') return Boolean(config.maa_event_shop?.enable)
  if (task.enable === 'maa_rg_enable')
    return config.maa_rg_enable === true || config.maa_rg_enable === 1
  return Boolean(config[task.enable])
}

const masteryBlockedReason = '需先在养成规划中开启自动合成'

// 任务的状态：有没有开关、是否已启用，以及不能启用的原因。
export function taskState(config, id) {
  const task = findTask(id)
  if (!task) return null
  const switchable = !['always', 'entries'].includes(task.enable)
  const enabled = isEnabled(config, task)
  const rewards = task.enable === 'rewards' ? getMaaRewardSelection(config) : null
  const blocked = task.id === 'training' && config.enable_crafting === false
  let status = ''
  if (task.enable === 'always') status = '随排班'
  if (task.enable === 'entries') {
    const entries = workshopEntries(config)
    const count = entries.filter((entry) => entry?.enabled).length
    status = entries.length ? `${count}/${entries.length} 条` : '未配置'
  }
  return {
    id: task.id,
    switchable,
    enabled,
    indeterminate: Boolean(rewards?.indeterminate),
    disabled: blocked && !enabled,
    blockedReason: blocked ? masteryBlockedReason : '',
    status
  }
}

export function setTaskEnabled(config, id, value) {
  const task = findTask(id)
  if (!task || ['always', 'entries'].includes(task.enable)) return false
  if (task.id === 'training' && value && config.enable_crafting === false) return false
  if (task.enable === 'event-shop') {
    config.maa_event_shop = { ...(config.maa_event_shop ?? {}), enable: Boolean(value) }
    return true
  }
  if (task.enable === 'rewards') {
    // 兑换会消耗凭证，只有逐项勾选才能开启。
    for (const key of value ? maaRewardFields : awardFields) config[key] = Boolean(value)
    return true
  }
  config[task.enable] = task.enable === 'maa_rg_enable' ? (value ? 1 : 0) : Boolean(value)
  return true
}

function joinParts(...parts) {
  return parts.filter(Boolean).join(' · ')
}

function hoursText(value) {
  const hours = Number(value)
  if (value === false || value === null || !Number.isFinite(hours) || hours <= 0) return ''
  return `${Number(hours.toFixed(2))} 小时`
}

const every = (value) => {
  const text = hoursText(value)
  return text ? `每 ${text}` : '间隔未设置'
}

// 任务什么时候执行、由谁执行。cadence 是节奏，note 补充它从哪里来，to 指向调整节奏的位置。
export function taskTiming(config, id) {
  const task = findTask(id)
  if (!task) return null
  const mower = 'Mower'
  const maa = 'MAA'
  switch (task.id) {
    case 'runorder':
      return { cadence: '订单完成前', runner: mower }
    case 'clue':
    case 'shop':
      return { cadence: '随线索任务', runner: mower }
    case 'workshop':
      return { cadence: '随基建任务', note: '宿舍安排完成后', runner: mower }
    case 'training':
      return { cadence: '按养成规划', runner: mower }
    case 'base':
      return { cadence: '心情过低时', runner: mower }
    case 'credit-fight':
      return { cadence: '每个游戏日一次', note: '随 MAA 日常', runner: maa }
    case 'rewards':
      return { cadence: '每个游戏日一次', note: '随 MAA 日常', runner: maa }
    case 'stage-plan':
      return {
        cadence: every(config.maa_gap),
        note: '日常任务间隔',
        runner: config.stage_plan_runner === 'mower' ? mower : maa
      }
    case 'event-shop':
      return {
        cadence: every(config.maa_gap),
        note: 'MAA 日常结束后',
        runner: maa
      }
    case 'depot':
      return {
        cadence: every(config.maa_gap),
        note: '日常任务间隔',
        runner: mower
      }
    case 'recruit':
      return { cadence: every(config.recruit_gap), runner: mower }
    case 'trust':
      return { cadence: every(config.trust_rotation_interval), runner: mower }
    case 'long': {
      const types = activeLongTaskTypes(config)
      const usesMaa = types.some((type) => longTaskTypes.find((item) => item.value === type)?.maa)
      const usesMower = types.some(
        (type) => !longTaskTypes.find((item) => item.value === type)?.maa
      )
      return {
        cadence: longTaskWindowText(config),
        note: '按运行 Mower 的电脑时间',
        runner: usesMaa && usesMower ? `${maa} 与 ${mower}` : usesMaa ? maa : mower
      }
    }
    default:
      return { cadence: '每个游戏日一次', note: '04:00 刷新', runner: mower }
  }
}

function stageSummary(config, now) {
  const plan = Array.isArray(config.maa_weekly_plan) ? config.maa_weekly_plan : []
  if (!plan.length) return '尚未设置周计划'
  const today = plan[getGameWeekdayIndex(now)]
  const stages = Array.isArray(today?.stage) ? today.stage : []
  if (!stages.length) return '今天未安排关卡'
  const labels = stages.map((stage) => formatStageLabel(stage) || stage)
  const shown = labels.slice(0, 2).join('、')
  return `今天 ${shown}${labels.length > 2 ? ` 等 ${labels.length} 关` : ''}`
}

function workshopSummary(config) {
  const entries = workshopEntries(config)
  if (!entries.length) return '尚未添加加工配置'
  const operators = [
    ...new Set(
      entries.filter((entry) => entry?.enabled && entry.operator).map((entry) => entry.operator)
    )
  ]
  if (!operators.length) return '所有加工配置均未启用'
  const shown = operators.slice(0, 3).join('、')
  return `${shown}${operators.length > 3 ? ` 等 ${operators.length} 名干员` : ''}合成材料`
}

function longTaskSummary(config) {
  const types = activeLongTaskTypes(config)
  const first = longTaskLabel(types[0]) || longTaskLabel(config.maa_long_task_type)
  return types.length > 1 ? `${first} 等 ${types.length} 类任务` : first
}

// 任务导航中任务名下方的一行，描述按已保存的配置会做什么。
export function taskSummary(config, id, now = new Date()) {
  switch (findTask(id)?.id) {
    case 'runorder':
      return joinParts(
        Number.isFinite(Number(config.run_order_delay))
          ? `提前 ${Number(config.run_order_delay)} 分钟进站`
          : '',
        config.run_order_grandet_mode?.enable ? '葛朗台跑单' : '无人机跑单'
      )
    case 'clue':
      return joinParts(
        config.clue_message_board_enable !== false ? '领取信息板信用' : '',
        config.leifeng_mode ? '雷锋模式' : ''
      )
    case 'shop': {
      // 阈值等于参考值时写出对应的基建，例如“二电 0.045”。
      const preset = matchCreditShopPreset(config.credit_shop_value_threshold)
      return joinParts(
        preset
          ? `${preset.label} ${preset.value}`
          : Number.isFinite(Number(config.credit_shop_value_threshold))
            ? `性价比阈值 ${Number(config.credit_shop_value_threshold)}`
            : '',
        Array.isArray(config.maa_mall_buy) && config.maa_mall_buy.length
          ? `优先 ${config.maa_mall_buy.length} 项`
          : ''
      )
    }
    case 'workshop':
      return workshopSummary(config)
    case 'training':
      return config.enable_crafting === false ? '' : '按养成规划专精'
    case 'base':
      return '心情过低时改用救急排班'
    case 'trust':
      return config.trust_rotation_prefer_low
        ? `优先信赖低于 ${config.trust_rotation_threshold}% 的干员`
        : '现任信赖满 200% 后更换'
    case 'skland': {
      const accounts = Array.isArray(config.skland_info) ? config.skland_info : []
      const selected = accounts.filter(
        (account) => hasSklandCredentials(account) && hasSklandSignInServer(account)
      ).length
      return accounts.length ? `${selected}/${accounts.length} 个账号签到` : '尚未添加森空岛账号'
    }
    case 'event-sign-in':
      return '补领已解锁的签到奖励'
    case 'mail':
      return config.mail_skip_clear_read !== false ? '跳过清除已读' : '领取后清除已读'
    case 'visit':
      return '收取好友基建信用'
    case 'rewards': {
      const { count } = getMaaRewardSelection(config)
      return `已选 ${count}/${awardFields.length} 项`
    }
    case 'report':
      return '用于基建报表与收益统计'
    case 'recruit':
      return joinParts(
        Number.isFinite(Number(config.recruitment_permit))
          ? `三星阈值 ${Number(config.recruitment_permit)} 张`
          : '',
        `五星${Number(config.recruit_auto_5) === 1 ? '自动' : '手动'}选择`
      )
    case 'credit-fight':
      return squadNames[Number(config.credit_fight?.squad)] ?? ''
    case 'stage-plan':
      return stageSummary(config, now)
    case 'event-shop': {
      const blacklist = config.maa_event_shop?.blacklist
      const reruns = config.maa_event_shop?.rerun_blacklist
      return (
        joinParts(
          blacklist?.length ? `黑名单 ${blacklist.length} 项` : '',
          reruns?.length ? `复刻设置 ${reruns.length} 期` : ''
        ) || '兑换全部有限商品'
      )
    }
    case 'depot': {
      const first = Array.isArray(config.skland_info) ? config.skland_info[0] : null
      if (!first) return '尚未添加森空岛账号'
      return `第一个森空岛账号的${first.cultivate_select === false ? 'B服' : '官服'}`
    }
    case 'long':
      return longTaskSummary(config)
    default:
      return ''
  }
}

export function taskUsesMaa(config, id) {
  const task = findTask(id)
  if (!task) return false
  if (['credit-fight', 'rewards', 'event-shop'].includes(task.id)) return true
  if (task.id === 'stage-plan') return config.stage_plan_runner !== 'mower'
  if (task.id === 'long')
    return activeLongTaskTypes(config).some(
      (kind) => longTaskTypes.find((type) => type.value === kind)?.maa
    )
  return false
}

// 已启用任务缺少的前置条件。只在任务启用时提示，并给出处理入口。
export function taskIssues(config, id, context = {}) {
  const task = findTask(id)
  const state = task && taskState(config, task.id)
  if (!state) return []
  const issues = []
  if (state.blockedReason)
    issues.push({
      text: state.blockedReason,
      action: { label: '前往养成规划', to: '/mastery-recommendation' }
    })
  if (!state.enabled) return issues
  const accounts = Array.isArray(config.skland_info) ? config.skland_info : []
  if (task.id === 'depot' && !hasSklandCredentials(accounts[0]))
    issues.push({ id: 'skland-account', text: '请填写第一个森空岛账号的手机号和密码' })
  if (task.id === 'skland') {
    const selected = accounts.filter(hasSklandSignInServer)
    if (!accounts.some(hasSklandCredentials))
      issues.push({ id: 'skland-account', text: '请填写至少一个森空岛账号的手机号和密码' })
    else if (!selected.length)
      issues.push({ id: 'skland-servers', text: '请为已填写手机号和密码的账号选择签到区服' })
    else if (!selected.every(hasSklandCredentials))
      issues.push({ id: 'skland-account', text: '请补全已选择签到区服的账号的手机号和密码' })
  }
  if (
    !context.managed &&
    !context.android &&
    taskUsesMaa(config, task.id) &&
    !String(config.maa_path ?? '').trim()
  )
    // fix 表示提示里可以直接填写：MAA 目录与设置中的是同一项，连接配置等其余设置仍在设置中。
    issues.push({
      text: '需要先设置 MAA 目录',
      fix: 'maa-path',
      action: { label: '更多 MAA 设置', to: settingsAnchorLocation('maa', 'maa-connection') }
    })
  if (task.id === 'long' && !scheduledLongTaskWindows(config).length)
    issues.push({ text: '未选执行时段，暂不会自动执行' })
  return issues
}

// 任务现在的状态，写在任务导航的每一行和任务标题旁：有开关的任务是“已启用”或“未启用”，
// 已启用但缺少前提条件时是“需要处理”；跑单和加工站合成没有开关，写它们怎样执行。
export function taskStatus(config, id, context = {}) {
  const state = taskState(config, id)
  if (!state) return null
  if (!state.switchable) return { label: state.status, tone: 'fixed' }
  if (!state.enabled) return { label: '未启用', tone: 'off' }
  if (taskIssues(config, id, context).length) return { label: '需要处理', tone: 'attention' }
  return { label: '已启用', tone: 'on' }
}

// 页面级的准备情况：直接启动的桌面实例还没有选择设备时，所有任务都无法执行。
export function readinessIssues(config, context = {}) {
  if (context.managed || context.android || !context.platformKnown) return []
  if (config.device_profile?.preset_id) return []
  return [
    {
      id: 'device',
      text: '未选择模拟器或设备，无法执行任务。',
      action: { label: '连接设备', to: settingsAnchorLocation('device', 'target') }
    }
  ]
}
