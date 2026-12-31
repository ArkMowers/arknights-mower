import axios, { AxiosError } from 'axios'
import { createMumuAdPreview } from './mumuAds'
import { previewRecyclingHistory } from './recycling'
import { materialRarities } from '../src/riic/recycling'
import workshopFormula from '../../arknights_mower/data/workshop_formula.json'
import screenshot from './screenshot.svg?raw'
import { DEFAULT_SKLAND_PREFERENCES } from '../src/stores/sklandPreferences.js'
import {
  createRecruitmentPreview,
  createRecruitmentStatisticsPreview,
  createRecruitmentTagGroupsPreview,
  createRecruitmentAccountPreview,
  createUnboundRecruitmentRewardsPreview,
  createRecruitmentManualPreview,
  createRecruitmentEventsPreview,
  previewRecruitmentOptions
} from './recruitment.js'
import { emptyStatistics } from '../src/recruitment/statistics'
import { bestCombinationForTags } from '../src/recruitment/manual'
import { calculateRecruitCombinations } from '../src/recruitment/calculator'
import { DEFAULT_BASELINE_CONFIG, DEFAULT_VIEW_PREFS } from '../src/utils/depot_inventory.js'
import { ORDER_PRICES, ORDER_TYPES } from '../src/utils/baseReport.js'
import { isValidRunningLogLayout } from '../src/utils/logLayoutConfig.js'
import {
  BlobReader,
  BlobWriter,
  TextReader,
  TextWriter,
  ZipReader,
  ZipWriter
} from '@zip.js/zip.js'

const clone = (value) => JSON.parse(JSON.stringify(value))
const previewGroups = [
  ['连接与运行', 'device', '设备与游戏连接', '示例设备身份、路径、截图与触控方式'],
  ['连接与运行', 'runtime', '运行参数', '示例性能与自动启动设置'],
  ['任务配置', 'daily', '日常任务', '示例日常任务开关'],
  ['任务配置', 'maa', 'MAA 设置', '示例 MAA 路径与更新设置'],
  ['任务配置', 'long', '长任务', '示例长任务开关与参数'],
  ['Mower 设置', 'accounts', '账号', '示例账号信息'],
  ['Mower 设置', 'notifications', '通知', '示例邮件设置'],
  ['Mower 设置', 'appearance', '界面与窗口', '示例界面主题'],
  ['Mower 设置', 'other_settings', '其他设置', '其余示例设置'],
  ['排班与计划', 'normal_plan', '正常排班', '示例主表与副表'],
  ['排班与计划', 'rescue_plan', '救急排班', '示例救急排班'],
  ['排班与计划', 'weekly_plan', '周计划', '示例 MAA 周计划'],
  ['数据', 'inventory', '库存', '示例库存数据']
].map(([section, key, label, description]) => ({ section, key, label, description }))

function previewFieldGroup(key) {
  if (['device', 'simulator', 'adb', 'maa_adb_path', 'package_type'].includes(key)) return 'device'
  if (['theme', 'webview'].includes(key)) return 'appearance'
  if (key === 'skland_info') return 'accounts'
  if (['account', 'pass_code', 'recipient', 'mail_enable', 'custom_smtp_server'].includes(key))
    return 'notifications'
  if (key.startsWith('maa_weekly_plan')) return 'weekly_plan'
  if (key.startsWith('automatic_rescue')) return 'rescue_plan'
  if (['start_automatically', 'performance_mode', 'screenshot_interval'].includes(key))
    return 'runtime'
  if (
    key.startsWith('maa_rg_') ||
    ['maa_long_task_type', 'sss', 'copilot', 'paradox'].includes(key)
  )
    return 'long'
  if (key.startsWith('maa_')) return 'maa'
  if (['check_mail_enable', 'event_sign_in_enable', 'report_enable', 'skland_enable'].includes(key))
    return 'daily'
  return 'other_settings'
}

const copilotLibraries = {
  copilot: [
    { id: 'c'.repeat(64), stage_name: 'OS-EX-6', title: '雪山降临 · 双核低配' },
    {
      id: 'd'.repeat(64),
      stage_name: 'OS-EX-8',
      title: '以人的名 · 自动编队',
      roster_check: {
        status: 'shortfall',
        can_borrow: true,
        gaps: [
          { slot: '塔露拉', candidates: [{ name: '塔露拉', reasons: ['精二30级，要求精二60级'] }] }
        ]
      }
    }
  ],
  paradox: [
    { id: 'e'.repeat(64), stage_name: 'mem_angel_1', title: '能天使 · 悖论模拟' },
    { id: 'f'.repeat(64), stage_name: 'mem_chen_1', title: '陈 · 悖论模拟' }
  ]
}

export function createPreviewConfiguration(config, theme = 'light') {
  return {
    ...clone(config),
    theme: ['light', 'dark', 'system'].includes(theme) ? theme : 'light',
    webview: { scale: 1, tray: true, ...clone(config.webview || {}) },
    recipient: Array.isArray(config.recipient) ? clone(config.recipient) : [],
    custom_smtp_server: {
      enable: false,
      server: '',
      encryption: 'starttls',
      ssl_port: 587,
      ...clone(config.custom_smtp_server || {})
    },
    ai_type: config.ai_type || 'deepseek',
    recruit_gap:
      Number.isFinite(config.recruit_gap) && config.recruit_gap >= 0 ? config.recruit_gap : 9,
    recruit_auto_5: [1, 2].includes(config.recruit_auto_5) ? config.recruit_auto_5 : 1,
    runtime_platform: 'windows',
    web_access_editable: true,
    adb: '127.0.0.1:16384',
    simulator: { name: 'MuMu12', index: 0 },
    maa_weekly_plan_active: '默认',
    // 示例周计划：周一和周日先打当期剿灭，资源关卡排在开放日，其余时间刷 1-7。
    maa_weekly_plan: [
      ['周一', ['Annihilation', 'AP-5', '1-7'], 0],
      ['周二', ['CE-6', '1-7'], 0],
      ['周三', ['CA-5', '1-7'], 0],
      ['周四', ['CE-6', '1-7'], 0],
      ['周五', ['PR-A-2', '1-7'], 0],
      ['周六', ['CE-6', '1-7'], 0],
      ['周日', ['Annihilation', 'CE-6', '1-7'], 2]
    ].map(([weekday, stage, medicine]) => ({ weekday, stage, medicine, sanity_threshold: 0 })),
    // 示例长任务时段：工作日凌晨打集成战略，周末下午打保全派驻。
    maa_long_task_weekly_windows: [
      { start: '0:00', end: '8:00', weekdays: [0, 1, 2, 3, 4] },
      { start: '13:00', end: '18:00', weekdays: [5, 6], task_type: 'sss' }
    ],
    maa_long_task_extra_windows: [],
    maa_rg_sleep_min: '0:00',
    maa_rg_sleep_max: '0:00',
    copilot: {
      ...config.copilot,
      scripts: [false, false, true].map((is_raid, index) => ({
        id: copilotLibraries.copilot[Math.min(index, 1)].id,
        is_raid,
        nav_name_override: ''
      }))
    },
    paradox: { ...config.paradox, scripts: copilotLibraries.paradox.map(({ id }) => ({ id })) },
    start_automatically: false,
    waiting_scene: {
      CONNECTING: [1, 10],
      UNKNOWN: [1, 10],
      LOADING: [2, 30],
      LOGIN_LOADING: [3, 10],
      LOGIN_MAIN_NOENTRY: [3, 10],
      OPERATOR_ONGOING: [10, 30],
      ...clone(config.waiting_scene || {})
    },
    resource_update: { enable: false, auto_update: false }
  }
}

// 订单类型的逐日示例计数：数量少且可复现，与 ORDER_PRICES 折算出的金额相符。
const previewTradingCounts = (offset) => ({
  但书_2000: 2 + (offset % 2),
  但书_2500: 2 + ((offset + 1) % 2),
  漏单_1000: 1 + ((offset + 2) % 2),
  漏单_1500: 1 + ((offset + 3) % 2),
  漏单_2000: offset % 2,
  龙舌兰: 1 + ((offset + 1) % 2),
  佩佩: (offset + 1) % 2,
  可露希尔: offset % 3 === 0 ? 1 : 0
})

// 基建报表示例：30 天产出，按日期生成稳定的起伏，不使用随机数。
// 贸易订单每天都有记录，金额与单数由已知订单类型加未知订单折算，保证与订单分布图自洽。
function previewBaseReport(today) {
  const end = new Date(`${today}T00:00:00`)
  const report = []
  const orundum = []
  const trading = []
  for (let offset = 30; offset >= 1; offset--) {
    const day = new Date(end)
    day.setDate(end.getDate() - offset)
    const date = day.toLocaleDateString('sv-SE')
    const wave = Math.sin(offset / 2.3)
    const gold = 70000 + Math.round(wave * 8000) + (offset % 4) * 1500
    const counts = previewTradingCounts(offset)
    let knownAmount = 0
    let knownCount = 0
    for (const type of ORDER_TYPES) {
      knownAmount += counts[type] * ORDER_PRICES[type]
      knownCount += counts[type]
    }
    const unknownAmount = 3000 * ((offset % 2) + 1)
    const unknownCount = unknownAmount / 1500
    const orders = knownCount + unknownCount
    const amount = knownAmount + unknownAmount
    report.push({
      日期: date,
      赤金: gold,
      作战录像: 22000 + Math.round(Math.cos(offset / 3) * 4000),
      龙门币订单: amount,
      龙门币订单数: orders,
      每单获取龙门币: Math.round(amount / orders)
    })
    orundum.push({ 日期: date, 合成玉: offset % 5 === 0 ? 0 : 160, 合成玉订单数量: 8 })
    trading.push({ 日期: date, ...counts })
  }
  // 示例里保留一天未读到赤金，演示缺失读数的显示。
  report[report.length - 6].赤金 = null
  return { report, orundum, trading }
}

// 离线预览可用 ?base_report_mode=stock 直接打开股票模式；Node 测试环境没有 location。
function previewReportMode() {
  if (typeof location === 'undefined') return 'standard'
  return new URLSearchParams(location.search).get('base_report_mode') === 'stock'
    ? 'stock'
    : 'standard'
}

// 用同一批逐日示例订单生成带记录时间的样本，再按请求周期汇总。
function previewOrderCandles(data, { startDate, endDate, period = '4h' }) {
  const seconds = { '1h': 3600, '4h': 14400, day: 86400 }[period]
  const parseDay = (date) => {
    if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return NaN
    const parsed = Date.parse(`${date}T04:00:00+08:00`)
    return new Date(parsed + 14400000).toISOString().slice(0, 10) === date ? parsed / 1000 : NaN
  }
  const start = parseDay(startDate)
  const end = parseDay(endDate) + 86400
  if (
    !seconds ||
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    end <= start ||
    end - start > 366 * 86400
  )
    throw new Error('订单记录查询参数无效')
  const candles = Array.from({ length: (end - start) / seconds }, (_, index) => {
    const time = start + index * seconds
    return {
      start: time,
      end: time + seconds,
      label: new Date((time + 28800) * 1000)
        .toISOString()
        .slice(0, period === 'day' ? 10 : 16)
        .replace('T', ' '),
      open: null,
      high: null,
      low: null,
      close: null,
      mean: null,
      count: 0,
      amount: 0
    }
  })
  for (const day of data.baseReport.trading) {
    let slot = 0
    for (const type of ORDER_TYPES) {
      for (let index = 0; index < (day[type] || 0); index++) {
        const time = parseDay(day['日期']) + slot++ * 4260
        if (time < start || time >= end) continue
        const bucket = candles[Math.floor((time - start) / seconds)]
        const price = ORDER_PRICES[type]
        bucket.open ??= price
        bucket.high = bucket.high === null ? price : Math.max(bucket.high, price)
        bucket.low = bucket.low === null ? price : Math.min(bucket.low, price)
        bucket.close = price
        bucket.count++
        bucket.amount += price
        bucket.mean = bucket.amount / bucket.count
      }
    }
  }
  return {
    period,
    startDate,
    endDate,
    timezone: 'Asia/Shanghai',
    dayStartHour: 4,
    candles,
    recordedCount: candles.reduce((sum, row) => sum + row.count, 0),
    amount: candles.reduce((sum, row) => sum + row.amount, 0)
  }
}

// 森空岛签到示例：近一年（365 天）、两个账号、四个游戏区服；结果按固定相位生成，刷新可复现。
const PREVIEW_SKLAND_PAIRS = [
  ['138****8000', '明日方舟官服'],
  ['138****8000', '终末地官服'],
  ['139****9000', '明日方舟官服'],
  ['139****9000', '明日方舟bilibili服']
]
const PREVIEW_SKLAND_REWARDS = [
  ['龙门币', 1000],
  ['合成玉', 300],
  ['赤金', 2],
  ['招聘许可', 1],
  ['技巧概要·卷3', 2],
  ['源岩', 5],
  ['装置', 1]
]
const PREVIEW_ENDFIELD_REWARDS = [
  ['嵌晶玉', 20],
  ['武器检查套组', 2],
  ['折金票', 5000],
  ['协议棱柱', 2],
  ['高级作战记录', 2],
  ['中级作战记录', 6],
  ['武器检查装置', 5],
  ['初级认知载体', 5]
]

function previewSklandDate(date, offset) {
  const value = new Date(`${date}T00:00:00`)
  value.setDate(value.getDate() + offset)
  return value.toLocaleDateString('sv-SE')
}

function previewSklandOutcome(rows) {
  const outcomes = new Set(rows.map((row) => row.outcome))
  if (outcomes.has('signed')) return 'signed'
  if (outcomes.has('repeated')) return 'repeated'
  return 'failed'
}

function previewSklandCurrentStreak(days, today) {
  const signed = new Set(days)
  let cursor = signed.has(today) ? today : previewSklandDate(today, -1)
  if (!signed.has(cursor)) return 0
  let count = 0
  while (signed.has(cursor)) {
    count++
    cursor = previewSklandDate(cursor, -1)
  }
  return count
}

function previewSklandLongestStreak(days) {
  let longest = 0
  let run = 0
  let previous = null
  for (const day of days) {
    run = previous && previewSklandDate(previous, 1) === day ? run + 1 : 1
    longest = Math.max(longest, run)
    previous = day
  }
  return longest
}

function previewSklandPairs(records, today) {
  const grouped = new Map()
  for (const record of records) {
    if (!grouped.has(record.pair)) grouped.set(record.pair, [])
    grouped.get(record.pair).push(record)
  }
  const pairs = []
  for (const [key, rows] of grouped) {
    const dates = [...new Set(rows.map((row) => row.date))].sort()
    const signedDays = dates.filter(
      (date) => previewSklandOutcome(rows.filter((row) => row.date === date)) !== 'failed'
    )
    const lastDate = dates.at(-1)
    pairs.push({
      key,
      account: rows[0].account,
      game: rows[0].game,
      game_group: rows[0].game_group,
      channel: rows[0].channel,
      first_date: dates[0],
      last_date: lastDate,
      record_days: dates.length,
      signed_days: signedDays.length,
      current_streak: previewSklandCurrentStreak(signedDays, today),
      longest_streak: previewSklandLongestStreak(signedDays),
      last_outcome: previewSklandOutcome(rows.filter((row) => row.date === lastDate))
    })
  }
  return pairs.sort(
    (left, right) =>
      left.account.localeCompare(right.account) || left.game.localeCompare(right.game)
  )
}

function previewSklandSlotRewards(gameGroup, position) {
  const rewards = gameGroup === '终末地' ? PREVIEW_ENDFIELD_REWARDS : PREVIEW_SKLAND_REWARDS
  const [item, count] = rewards[position % rewards.length]
  return [{ item, count }]
}

function previewSklandHistory(today) {
  const records = []
  const claims = new Map()
  for (let offset = 364; offset >= 0; offset--) {
    const date = previewSklandDate(today, -offset)
    for (const [index, [account, game]] of PREVIEW_SKLAND_PAIRS.entries()) {
      const phase = (offset + index * 5) % 31
      let outcome = 'signed'
      if (offset === 0) outcome = index === 3 ? 'repeated' : 'signed'
      else if (phase === 0) outcome = 'failed'
      else if (phase === 7) {
        if (index !== 1) continue
        outcome = 'external'
      } else if (phase === 13) outcome = 'repeated'

      const gameGroup = game.startsWith('终末地') ? '终末地' : '明日方舟'
      const pair = `${account}::${game}`
      const roleKey = `preview-role-${index + 1}`
      const monthKey = `${pair}::${date.slice(0, 7)}`
      let signedDates = claims.get(monthKey)
      if (!signedDates) {
        signedDates = []
        claims.set(monthKey, signedDates)
      }
      const position = signedDates.length
      if (outcome !== 'failed') signedDates.push(date)
      if (outcome === 'external') continue
      const record = {
        date,
        account,
        game,
        game_group: gameGroup,
        channel: game.slice(gameGroup.length) || '未知区服',
        pair,
        role_key: roleKey,
        event_id: `${roleKey}:${date}`,
        outcome,
        reward: '',
        item: null,
        count: 0
      }
      if (outcome === 'signed') {
        for (const { item, count } of previewSklandSlotRewards(gameGroup, position)) {
          records.push({ ...record, reward: `${item}×${count}`, item, count })
        }
      } else if (outcome === 'repeated') {
        records.push({ ...record, reward: '请勿重复签到！' })
      } else {
        records.push({ ...record, reward: '服务暂时不可用，签到失败' })
      }
    }
  }
  return {
    today,
    records,
    claims,
    pairs: previewSklandPairs(records, today),
    accounts: [...new Set(records.map((record) => record.account))].sort(),
    games: [...new Set(records.map((record) => record.game))].sort()
  }
}

function previewSklandPayload(history, params) {
  const today = history.today
  const start = params.startDate || previewSklandDate(today, -29)
  const end = params.endDate || today
  const account = params.account || null
  const game = params.game || null
  const matches = (row) => (!account || row.account === account) && (!game || row.game === game)
  const pairs = history.pairs.filter(matches)
  const rows = history.records.filter((row) => matches(row) && row.date >= start && row.date <= end)
  const todayRows = history.records.filter((row) => matches(row) && row.date === today)
  const counts = { signed: 0, repeated: 0, failed: 0, pending: 0 }
  for (const pair of pairs) {
    const pairRows = todayRows.filter((row) => row.pair === pair.key)
    counts[pairRows.length ? previewSklandOutcome(pairRows) : 'pending'] += 1
  }
  return {
    range: { start, end },
    today: { date: today, ...counts, total: pairs.length },
    today_records: todayRows.sort(
      (left, right) =>
        left.account.localeCompare(right.account) || left.game.localeCompare(right.game)
    ),
    accounts: history.accounts,
    games: history.games,
    pairs,
    records: rows.sort(
      (left, right) =>
        right.date.localeCompare(left.date) ||
        right.account.localeCompare(left.account) ||
        right.game.localeCompare(left.game)
    )
  }
}

function previewSklandMonthlyRewards(history, date = history.today) {
  const [year, month] = date.split('-').map(Number)
  const length = new Date(Date.UTC(year, month, 0)).getUTCDate()
  const roleKeys = new Map(history.records.map(({ pair, role_key }) => [pair, role_key]))
  return history.pairs.map(({ key, account, game, game_group }) => {
    const signedDates = (history.claims.get(`${key}::${date.slice(0, 7)}`) || []).filter(
      (day) => day <= date
    )
    const claimed = signedDates.length
    const signedToday = signedDates.includes(date)
    return {
      account,
      game,
      role_index: 1,
      role_key: roleKeys.get(key),
      display_name:
        game_group === '终末地'
          ? '塔卫二管理员'
          : game.includes('bilibili')
            ? '罗德岛巡查员'
            : '罗德岛博士',
      progress_date: date,
      signed_today: signedToday,
      ...(game_group === '明日方舟' ? { signed_dates: signedDates } : {}),
      reward_slots: Array.from({ length }, (_, index) => ({
        index: index + 1,
        done: index < claimed,
        available: !signedToday && index === claimed,
        rewards: previewSklandSlotRewards(game_group, index)
      }))
    }
  })
}

function previewLogTime(milliseconds) {
  const value = new Date(milliseconds)
  const pad = (part, length = 2) => String(part).padStart(length, '0')
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())} ${pad(
    value.getHours()
  )}:${pad(value.getMinutes())}:${pad(value.getSeconds())},${pad(value.getMilliseconds(), 3)}`
}

// 生成一段带结构化 group/room/agents 的示例日志：
// 末尾保留一次已完成的场景等待（显示时长徽标）和一次进行中的等待（显示流末状态行）。
function createPreviewLogs() {
  const now = Date.now()
  const blocks = [
    [
      ['base-scheduler', 'INFO', '安排干员：但书 → 贸易站 B101'],
      [
        'base-scheduler',
        'INFO',
        "房间 贸易站  ['干员: 但书, 心情: 18.2', '干员: 龙舌兰, 心情: 20.1']"
      ],
      ['base-scheduler', 'INFO', '等待动画'],
      ['base-scheduler', 'INFO', '进驻设施完成', { room: 'room_1_1', agents: ['但书'] }],
      ['base-scheduler', 'INFO', '检查宿舍空床与恢复接管'],
      ['base-scheduler', 'INFO', '添加宿舍恢复接管任务完成'],
      ['base-scheduler', 'INFO', '实时心情计算耗时：基建调度累计 0.006 秒']
    ],
    [
      ['recognition', 'INFO', 'Scene 201: 基建全局视角'],
      ['recognition', 'INFO', 'Scene 202: 基建待办事项'],
      ['recognition', 'INFO', 'Scene 201: 基建全局视角']
    ],
    [
      ['base-scheduler', 'INFO', '安排干员：龙舌兰 → 制造站 B202'],
      ['base-scheduler', 'INFO', '无人机加速完成，制造站剩余 2 次'],
      ['base-scheduler', 'INFO', '下一次任务：需要安排 3 名干员回班']
    ],
    [
      ['recruitment', 'INFO', '1号招募位：招募获得：史都华德', { agents: ['史都华德'] }],
      [
        'recruitment',
        'INFO',
        '1号招募位：识别标签：重装干员、辅助干员、治疗、费用回复、输出',
        {
          recruitment: {
            event: 'tags',
            tags: ['重装干员', '辅助干员', '治疗', '费用回复', '输出'],
            rarity: null
          }
        }
      ],
      [
        'recruitment',
        'INFO',
        '1号招募位：开始招募，选择标签：治疗、费用回复，时长：9小时',
        { recruitment: { event: 'start', tags: ['治疗', '费用回复'], rarity: 4 } }
      ],
      [
        'recruitment',
        'INFO',
        '2号招募位：识别标签：重装干员、先锋干员、近战位、防护、费用回复',
        {
          recruitment: {
            event: 'tags',
            tags: ['重装干员', '先锋干员', '近战位', '防护', '费用回复'],
            rarity: null
          }
        }
      ],
      ['recruitment', 'INFO', '2号招募位：开始招募，不选标签，时长：9小时'],
      [
        'recruitment',
        'INFO',
        '3号招募位：发现稀有标签：先锋干员＋支援；近战位＋控场',
        {
          recruitment: {
            event: 'rare',
            rarity: 5,
            combinations: [
              { tags: ['先锋干员', '支援'], rarity: 5 },
              { tags: ['近战位', '控场'], rarity: 5 }
            ]
          }
        }
      ],
      ['recruitment', 'INFO', '3号招募位：保留标签，等待手动选择'],
      [
        'recruitment',
        'INFO',
        '4号招募位：发现稀有标签：高级资深干员',
        {
          recruitment: {
            event: 'rare',
            rarity: 6,
            combinations: [{ tags: ['高级资深干员'], rarity: 6 }]
          }
        }
      ],
      ['recruitment', 'INFO', '4号招募位：保留标签，等待手动选择']
    ],
    [
      ['base-scheduler', 'INFO', '收取贸易站订单，预计获得 1200 龙门币'],
      ['base-scheduler', 'INFO', '收取制造站产物：聚酸酯组'],
      ['base-scheduler', 'INFO', '检查干员心情：菲亚梅塔 12.4'],
      ['base-scheduler', 'INFO', '安排干员：菲亚梅塔 → 训练室'],
      ['base-scheduler', 'INFO', '第 8 次任务结束']
    ],
    [
      ['depot-recognition', 'INFO', '仓库扫描: 从主界面点击仓库界面'],
      ['depot-recognition', 'INFO', '仓库扫描完成，识别到 42 种材料'],
      ['depot-recognition', 'INFO', '仓库扫描: 删除一次空物品'],
      ['depot-recognition', 'INFO', '仓库扫描: 回到桌面']
    ],
    [
      ['device-control', 'INFO', '游戏不在前台，正在把游戏调到前台...'],
      ['device-control', 'ERROR', '截图识别结果需要复核，当前界面保留上一帧'],
      ['device-control', 'INFO', '设备初始化完成：127.0.0.1:16384']
    ],
    [
      ['base-scheduler', 'INFO', '线索交流时间已更新'],
      ['base-scheduler', 'INFO', '检查线索：已有 4 条线索'],
      ['base-scheduler', 'INFO', '赠送线索给好友'],
      ['base-scheduler', 'INFO', '开始比较跑单任务'],
      ['base-scheduler', 'INFO', '休息 45 分钟，到 18:46:08 开始工作']
    ],
    [
      ['local-operation', 'INFO', '开始刷理智：1-7'],
      ['local-operation', 'INFO', '1-7 本轮完成 6 次作战，还剩 12 次'],
      ['local-operation', 'WARNING', '1-7 代理作战失败，结束本次刷关'],
      ['local-operation', 'INFO', '离下一个任务开始不到 5 分钟，结束本次刷关']
    ]
  ]
  const logs = []
  for (const block of blocks) {
    for (const [group, level, msg, extra] of block) {
      const at = now - 120000 + logs.length * 1900
      logs.push({ at, t: previewLogTime(at), level, msg, group, ...(extra ?? {}) })
    }
  }
  const tail = [
    ['base-scheduler', 'INFO', '安排干员：但书 → 贸易站 B101'],
    ['base-scheduler', 'INFO', '房间 贸易站 心情已读取'],
    ['recognition', 'INFO', 'Scene 9998: 场景跳转时的等待界面'],
    [
      'recognition',
      'INFO',
      '本次【场景跳转时的等待界面】使用联网等待补偿，等待上限由90秒延长至120秒。'
    ],
    ['recognition', 'INFO', 'Scene 201: 基建全局视角'],
    ['local-operation', 'INFO', '开始刷理智：1-7'],
    ['local-operation', 'INFO', '1-7 本轮完成 6 次作战，还剩 12 次'],
    ['local-operation', 'WARNING', '1-7 代理作战失败，结束本次刷关'],
    ['device-control', 'INFO', '游戏不在前台，正在把游戏调到前台...'],
    ['device-control', 'INFO', '设备初始化完成：127.0.0.1:16384'],
    ['base-scheduler', 'INFO', '检查宿舍空床与恢复接管'],
    [
      'base-scheduler',
      'INFO',
      '休息至 18:46:08，随后执行安排干员；贸易站 B201：Current、但书、龙舌兰',
      {
        task: {
          header: '休息至 18:46:08，随后执行安排干员',
          title: '安排干员',
          rooms: [{ id: 'room_2_1', label: '贸易站 B201', agents: ['Current', '但书', '龙舌兰'] }],
          backups: [],
          targets: []
        }
      }
    ],
    ['recognition', 'INFO', 'Scene 9998: 场景跳转时的等待界面'],
    [
      'recognition',
      'INFO',
      '本次【场景跳转时的等待界面】使用联网等待补偿，等待上限由90秒延长至120秒。'
    ]
  ]
  let at = now - 28000
  for (const [group, level, msg, extra] of tail) {
    logs.push({ at, t: previewLogTime(at), level, msg, group, ...(extra ?? {}) })
    at += 1900
  }
  return logs
}

export function createPreviewData(config, options = {}) {
  const date = new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const logs = createPreviewLogs()
  const tasks = [
    {
      time: `${date}T08:45:00.000`,
      plan: {
        room_1_1: ['能天使', '德克萨斯', '拉普兰德'],
        dormitory_1: ['菲亚梅塔', '推进之王', null]
      },
      type: { display_value: '基建换班' }
    },
    {
      time: `${date}T09:00:00.000`,
      plan: {},
      type: { display_value: '刷新跑单时间' },
      meta_data: 'room_2_1',
      presentation: {
        title: '刷新跑单时间',
        rooms: [],
        backups: [],
        targets: [{ id: 'room_2_1', label: '贸易站 B201' }]
      }
    },
    {
      time: `${date}T09:15:00.000`,
      plan: {},
      type: { display_value: '无人机加速' },
      meta_data: '制造站 B202 · 示例'
    },
    {
      time: `${date}T09:30:00.000`,
      plan: { room_2_2: ['桃金娘', '白面鸮', '赫默'] },
      type: { display_value: '基建换班' }
    },
    {
      time: `${date}T10:00:00.000`,
      plan: {},
      type: { display_value: '技能专精' },
      meta_data: '训练室 · 示例'
    }
  ]
  return {
    config: clone(config),
    logs,
    tasks,
    // 离线示例使用与只读状态接口相同的事实字段，不代表真实设备执行结果。
    activities: {
      recruit: {
        last_checked_at: `${date}T09:30:00+08:00`,
        next_eligible_at: `${date}T10:30:00+08:00`
      },
      depot: { last_checked_at: `${date}T09:15:00+08:00` },
      clue: { exchange_ends_at: `${date}T18:00:00+08:00` },
      drone: { last_checked_at: `${date}T09:10:00+08:00` },
      reload: { last_checked_at: `${date}T08:30:00+08:00` },
      'stage-plan': {
        last_observation: {
          at: `${date}T09:35:00+08:00`,
          runner: 'mower',
          outcome: 'completed',
          stage: '1-7',
          executed_runs: 3
        }
      },
      annihilation: {},
      mission: {},
      base: { scheduled_count: 2, next_task_at: `${date}T10:00:00+08:00` },
      runorder: { scheduled_count: 1, next_task_at: `${date}T10:15:00+08:00` },
      dorm: { blocked_count: 1 },
      workshop: {},
      training: {},
      shop: {},
      trust: {},
      fiammetta: { scheduled_count: 1, next_task_at: `${date}T11:00:00+08:00` },
      long: { progress: { completed: 1, total: 3, failed: false, rounds: 2, round_total: 5 } }
    },
    status: 'running',
    baseReport: previewBaseReport(date),
    recycling: {
      today: date,
      mode: new URLSearchParams(globalThis.location?.search).get('recycling')
    },
    skland: previewSklandHistory(date),
    recruitment: createRecruitmentPreview(undefined, options),
    recruitmentAccount: createRecruitmentAccountPreview(),
    // 公招手动处理与事件分页：页面开关见 previewRecruitmentOptions。
    recruitmentOptions: {
      manual: options.manual !== false,
      manualQueued: options.manualQueued === true,
      empty: options.empty === true
    },
    recruitmentManual: createRecruitmentManualPreview(undefined, options),
    incomeSettings: {
      base_algorithm: 2,
      base_algorithm_saved: true,
      ratios: { experience: 0.9568, gold: 0.76544, order: 0.23456, efficiency: 1 }
    },
    plan: { conf: { ling_xi: 1 }, plan1: {}, backup_plans: [], facility_levels: {} },
    layout: { screenshot_height: 180, task_height: 132, rail_width: null },
    sidebar: null,
    depotPreferences: null,
    sklandPreferences: { ...DEFAULT_SKLAND_PREFERENCES },
    appearance: {
      software_version_display: 'version',
      software_version_language: 'en',
      watermark_visible: true,
      task_settings_layout: 'checklist',
      task_settings_favorites: [...legacySettingsFavorites],
      configuration_layout: 'separate',
      task_navigation_order: { groups: [], entries: [] },
      settings_navigation_order: { groups: [], entries: [] },
      configuration_navigation_width: null,
      base_report_mode: previewReportMode(),
      halloween_mode: 'auto',
      christmas_mode: 'auto',
      task_queue_display: 'portraits',
      running_log_layout: 'right_rail'
    }
  }
}

// 后端仍读写旧版全部设置的常用列表；页面不再使用它，离线预览保留相同的默认值和校验。
const legacySettingsFavorites = ['device', 'stage-plan', 'long']

function validLegacySettingsFavorites(value) {
  return (
    Array.isArray(value) &&
    value.length <= 100 &&
    value.every((id) => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,100}$/.test(id)) &&
    new Set(value).size === value.length
  )
}

// 任务配置和设置右侧导航的顺序：分组和条目两个标识列表，缺少的一项按空列表保存。
function validNavigationOrder(value) {
  return (
    Boolean(value) &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    Object.keys(value).every((key) => key === 'groups' || key === 'entries') &&
    (!Object.hasOwn(value, 'groups') || validLegacySettingsFavorites(value.groups)) &&
    (!Object.hasOwn(value, 'entries') || validLegacySettingsFavorites(value.entries))
  )
}

function merge(target, patch) {
  for (const [key, value] of Object.entries(patch)) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      target[key] = merge(target[key] && typeof target[key] === 'object' ? target[key] : {}, value)
    } else target[key] = value
  }
  return target
}

function unavailableDevicePreview() {
  return {
    kind: 'preflight',
    ok: false,
    host_platform: 'windows',
    status: 'unavailable',
    serial: '',
    observations: {},
    error: {
      code: 'preview_unavailable',
      message: '离线预览仅展示示例界面，不能连接或检测真实设备。',
      action: 'none',
      fields: []
    }
  }
}

function previewDecorations(appearance, changes = {}) {
  const modes = {
    halloween_mode: appearance.halloween_mode,
    christmas_mode: appearance.christmas_mode
  }
  if (modes.halloween_mode === 'on' && modes.christmas_mode === 'on') modes.halloween_mode = 'auto'
  for (const key of Object.keys(modes)) {
    if (key in changes) modes[key] = changes[key]
    else if (
      modes[key] === 'on' &&
      (changes.christmas_mode === 'on' || changes.halloween_mode === 'on')
    )
      modes[key] = 'auto'
  }
  return modes
}

export function createPreviewAdapter(data, requests = []) {
  const rerunStatus = {
    event: {
      key: 'act46sre:1795291200',
      name: '雪山降临1101 · 复刻',
      stages: Array.from({ length: 10 }, (_, i) => ({ code: `OS-${i + 1}` }))
    },
    progress: { 'OS-1': 'completed', 'OS-3': 'attempted', 'OS-7': 'failed', 'OS-8': 'failed' },
    failure_reasons: { 'OS-7': '未能在地图上找到目标关卡', 'OS-8': '代理作战未通过关卡' },
    retryable_failures: ['OS-7'],
    stage_seconds: 240
  }
  const previousMonthEnd = previewSklandDate(`${data.skland.today.slice(0, 7)}-01`, -1)
  const previousMonth = previousMonthEnd.slice(0, 7)
  const previousSklandRewards = {
    month: previousMonth,
    cached: true,
    pairs: previewSklandMonthlyRewards(data.skland, previousMonthEnd),
    warnings: [],
    earliest_month: previousMonth
  }
  let sklandRewards = {
    month: data.skland.today.slice(0, 7),
    cached: false,
    pairs: [],
    warnings: [],
    earliest_month: previousMonth
  }
  const diagnosticFrames = new Map(
    data.logs
      .filter(({ level }) => level === 'WARNING' || level === 'ERROR')
      .map(({ at }) => [at, `preview/${BigInt(at) * 1000000n}.png`])
  )
  const previewFramePaths = new Set(diagnosticFrames.values())
  const networkSettings = { http_proxy: '', github_proxy: '', github_token: '' }
  const softwareVersion = '4.1.6-preview'
  const softwareChannels = [
    { value: 'stable', label: '正式版', description: '跟随正式 Release，适合日常使用。' },
    { value: 'beta', label: '公测版', description: '提前体验修复和功能，可能存在不稳定行为。' },
    { value: 'dev', label: '开发版', description: '接收 Nightly 更新，可能存在不稳定行为。' }
  ]
  const softwareSettings = {
    channel: 'beta',
    background: true,
    auto_check: false,
    auto_update: false
  }
  function softwareCheck(channel) {
    return {
      ok: true,
      channel,
      version: channel === 'stable' ? softwareVersion : '4.1.7-beta.1',
      available: channel !== 'stable',
      downgrade: false,
      check_id: `preview-${channel}`,
      checked_at: Date.now() / 1000,
      message: '离线预览 · 版本检查示例，安装操作不可用。',
      notes: '此处展示示例发布说明。检查与设置修改仅保存在当前预览中。',
      url: 'https://github.com/ArkMowers/arknights-mower/releases'
    }
  }
  let softwareLastCheck = softwareCheck(softwareSettings.channel)
  const defaults = { config: clone(data.config), plan: clone(data.plan) }
  const snapshots = { 'preview-default': clone(defaults) }
  const profiles = [{ id: 'preview-default', name: '默认档案' }]
  let activeId = 'preview-default'
  let generation = '0'
  let nextId = 0
  const profileList = () => ({
    ok: true,
    active_id: activeId,
    generation,
    profiles: clone(profiles),
    groups: clone(previewGroups),
    busy: data.status === 'running'
  })
  function fail(config, message, status = 400, code = 'ERR_PREVIEW_OPERATION') {
    throw new AxiosError(message, code, config, undefined, {
      status,
      data: { ok: false, message, code: status === 409 ? 'configuration_changed' : code },
      config
    })
  }
  const copilotProgress = new Map()
  function currentQueue(kind) {
    const { scripts = [], run_id = '' } = data.config[kind] || {}
    const key = JSON.stringify([kind, run_id, scripts])
    const profileKey = activeId + ':' + kind
    let queue = copilotProgress.get(profileKey)
    if (queue?.queue_key !== key) {
      queue = {
        queue_key: key,
        run_id,
        scripts: clone(scripts),
        items: scripts.map(() => 'pending')
      }
      copilotProgress.set(profileKey, queue)
    }
    queue.completed =
      queue.items.length > 0 && queue.items.every((status) => status === 'completed')
    return queue
  }
  for (const kind of ['copilot', 'paradox']) {
    const queue = currentQueue(kind)
    if (queue.items.length && queue.scripts[0].id === copilotLibraries[kind][0].id)
      queue.items[0] = 'completed'
  }
  function selection(config, selected) {
    if (
      !Array.isArray(selected) ||
      selected.some((key) => !previewGroups.some((group) => group.key === key))
    )
      fail(config, '配置选择项目无效')
    return selected
  }
  function activate(config, id, incoming, selected) {
    selection(config, selected)
    snapshots[activeId] = { config: clone(data.config), plan: clone(data.plan) }
    const combined = {}
    for (const [index, source] of [incoming.config, data.config].entries()) {
      for (const [key, value] of Object.entries(source)) {
        if ((index === 1) === selected.includes(previewFieldGroup(key)))
          combined[key] = clone(value)
      }
    }
    data.config = combined
    data.plan = clone(selected.includes('normal_plan') ? data.plan : incoming.plan)
    activeId = id
    generation = `preview-generation-${++nextId}`
    snapshots[id] = { config: clone(data.config), plan: clone(data.plan) }
    return { ...profileList(), message: '离线示例配置已切换', recovery_path: '离线预览 · 内存示例' }
  }
  function create(config, name, incoming, selected) {
    if (typeof name !== 'string' || !name.trim() || name.trim().length > 64)
      fail(config, '请输入 1 至 64 个字符的配置名称')
    if (profiles.length >= 20) fail(config, '最多保存 20 套示例配置')
    if (profiles.some((profile) => profile.name.toLowerCase() === name.trim().toLowerCase()))
      fail(config, '已存在同名配置')
    selection(config, selected)
    const id = `preview-profile-${nextId + 1}`
    profiles.push({ id, name: name.trim() })
    return activate(config, id, incoming, selected)
  }
  let logBackground = null
  let growthChipFarming = null
  const mumuAds = createMumuAdPreview()
  // 刷理智方案：离线预览在内存中保存各方案的周计划，并提供一期示例活动；
  // 方案包含示例活动关卡时，活动结束时间为预览打开约三天半之后。
  const weeklyPlans = {}
  const weeklyPlanInventory = {}
  const weeklyPlanFallbacks = {}
  const weeklyPlanSwitchTimes = {}
  const previewEventEnd = Math.floor((Date.now() + 3.5 * 86400000) / 1000)
  // 常驻关卡的主要掉落，与后端 maa_stage_inventory.DEFAULT_STAGE_DROP_IDS 一致。
  const previewStageDrops = [
    ['1-7', '固源岩'],
    ['LS-6', '高级作战记录', '中级作战记录'],
    ['CE-6', '龙门币'],
    ['AP-5', '采购凭证'],
    ['SK-5', '碳素组', '碳素', '家具零件'],
    ['CA-5', '技巧概要·卷3', '技巧概要·卷2', '技巧概要·卷1'],
    ['PR-A-1', '重装芯片', '医疗芯片'],
    ['PR-A-2', '重装芯片组', '医疗芯片组'],
    ['PR-B-1', '狙击芯片', '术师芯片'],
    ['PR-B-2', '狙击芯片组', '术师芯片组'],
    ['PR-C-1', '先锋芯片', '辅助芯片'],
    ['PR-C-2', '先锋芯片组', '辅助芯片组'],
    ['PR-D-1', '近卫芯片', '特种芯片'],
    ['PR-D-2', '近卫芯片组', '特种芯片组']
  ]

  const previewEventStages = [
    ['XS-8', '30013', '固源岩组', 42],
    ['XS-7', '30023', '糖组', 17],
    ['XS-6', '30033', '聚酸酯组', 9],
    ['XS-5', '30012', '固源岩', 28]
  ].map(([code, id, name, count]) => ({
    value: code,
    label: `${code}:${name}(库存:${count})`,
    code,
    materials: [{ id, name }]
  }))
  const emptyInventory = () => ({ enabled: false, limit_rules: [], ratio_rules: [] })
  function ensureWeeklyPlans() {
    const active = data.config.maa_weekly_plan_active || '默认'
    if (!weeklyPlans[active]) weeklyPlans[active] = clone(data.config.maa_weekly_plan || [])
    return active
  }
  function weeklyPlanMetadata() {
    const eventValues = new Set(previewEventStages.map((stage) => stage.value))
    const endTimes = {}
    for (const [key, plan] of Object.entries(weeklyPlans)) {
      if (plan.some((day) => (day.stage || []).some((stage) => eventValues.has(stage))))
        endTimes[key] = previewEventEnd
    }
    return {
      activity_fallbacks: clone(weeklyPlanFallbacks),
      activity_fallback_switch_times: clone(weeklyPlanSwitchTimes),
      activity_plan_end_times: endTimes
    }
  }
  // 养成规划示例数据按需加载，其他预览页面不必创建这部分示例对象。
  let growthAdapter = null
  let growthLoading = null
  function loadGrowth() {
    if (growthAdapter) return Promise.resolve(growthAdapter)
    if (!growthLoading) {
      growthLoading = Promise.all([import('./growthFixture.js'), import('./growthAdapter.js')])
        .then(([{ createGrowthPreview }, { createGrowthAdapter }]) => {
          growthAdapter = createGrowthAdapter(createGrowthPreview())
          return growthAdapter
        })
        .catch((error) => {
          growthLoading = null
          throw error
        })
    }
    return growthLoading
  }
  function isGrowthPath(target) {
    return (
      target === '/mastery-recommendation' ||
      target.startsWith('/mastery-plan') ||
      target === '/growth-plan' ||
      target === '/mastery-t3-summary' ||
      target === '/growth-survey' ||
      target === '/growth-crafting-order' ||
      target === '/mastery-route' ||
      target === '/mastery-route/settings' ||
      target === '/cultivate-fetch' ||
      target === '/workshop-status' ||
      target === '/workshop-auto-config' ||
      target.startsWith('/workshop-operators') ||
      target === '/operator'
    )
  }
  return async (config) => {
    const method = (config.method || 'get').toUpperCase()
    const requestUrl = new URL(config.url, 'http://mower-preview.invalid')
    const path = requestUrl.pathname
    requests.push({ method, path })
    if (requests.length > 100) requests.shift()
    if (
      method === 'POST' &&
      ['/network/settings', '/network/test'].includes(path) &&
      (config.headers?.get?.('X-Mower-Settings') ?? config.headers?.['X-Mower-Settings']) !== '1'
    )
      fail(config, '网络设置请求缺少确认标识', 403)
    const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data
    // 养成规划使用独立的示例数据与内存状态，先于通用配置校验处理。
    // Axios 自定义适配器不会把 config.params 并进 url，这里手动合并查询参数。
    if (isGrowthPath(path)) {
      const growthQuery = new URLSearchParams(requestUrl.searchParams)
      for (const [key, value] of Object.entries(config.params || {})) {
        if (value !== undefined && value !== null) growthQuery.set(key, String(value))
      }
      const growthResult = (await loadGrowth()).handle({
        method,
        path,
        query: growthQuery,
        body
      })
      if (!growthResult.unhandled) {
        if (growthResult.status && growthResult.status >= 400) {
          fail(
            config,
            growthResult.data?.error || growthResult.data?.message || '离线预览接口返回错误',
            growthResult.status,
            'ERR_PREVIEW_OPERATION'
          )
        }
        return {
          status: growthResult.status || 200,
          statusText: 'OK',
          data: growthResult.data,
          headers: {},
          config
        }
      }
    }
    const supplied =
      config.headers?.get?.('X-Mower-Config-Generation') ??
      config.headers?.['X-Mower-Config-Generation']
    if (
      ['POST', 'PATCH', 'PUT', 'DELETE'].includes(method) &&
      !path.startsWith('/gui/') &&
      supplied !== generation &&
      !(generation === '0' && supplied == null)
    ) {
      fail(config, '当前配置已切换，请重新加载页面', 409)
    }
    let result
    if (path === '/gui/log-background' && ['GET', 'PUT', 'DELETE'].includes(method)) {
      if (method === 'PUT') {
        if (
          !(body instanceof Blob) ||
          !['image/png', 'image/jpeg', 'image/webp'].includes(body.type) ||
          body.size > 8 * 1024 * 1024
        )
          fail(config, '请选择不超过 8 MiB 的 PNG、JPEG 或 WebP 图片')
        logBackground = new Blob([body], { type: 'image/webp' })
      } else if (method === 'DELETE') logBackground = null
      return {
        status: logBackground ? 200 : 204,
        statusText: 'OK',
        data: logBackground || '',
        headers: { 'cache-control': 'no-store' },
        config
      }
    }
    if (path === '/recruitment/account' && ['POST', 'DELETE'].includes(method)) {
      if (method === 'POST') {
        const selected = data.recruitmentAccount.accounts.find(
          (item) => item.account_key === body?.account_key
        )
        if (!selected) fail(config, '请选择公招使用的森空岛账号')
        data.recruitmentAccount.binding = { ...selected, bound_at: Date.now() / 1000 }
      } else data.recruitmentAccount.binding = null
      return {
        status: 200,
        statusText: 'OK',
        data: clone(data.recruitmentAccount),
        headers: { 'cache-control': 'no-store' },
        config
      }
    }
    // 公招手动处理：与后端 /recruitment/manual 的校验和状态流转保持一致。
    function activeManualItems() {
      return data.recruitmentManual.items.filter(
        (item) => item.status === 'awaiting_choice' || item.status === 'queued'
      )
    }
    if (path === '/recruitment/actions' || path.startsWith('/recruitment/actions/')) {
      const actions = (data.recruitActions ??= [])
      for (const check of actions.filter((a) => a.action === 'check')) {
        const elapsed = Date.now() - check.id
        if (elapsed >= 5000) actions.splice(actions.indexOf(check), 1)
        else if (elapsed >= 2500) check.status = 'running'
      }
      if (method === 'POST') {
        const parent = actions.find((a) => a.slot === body.slot)
        if (parent && parent.id === body.parent_id) parent.rush = true
        else if (parent) fail(config, '该公招位已有操作', 409)
        else
          actions.push({
            ...body,
            id: Date.now(),
            status: 'queued',
            ...(body.action === 'check'
              ? {}
              : {
                  minutes:
                    body.minutes ??
                    (body.tags?.includes('支援机械') ? 230 : body.tags?.includes('新手') ? 60 : 540)
                })
          })
      } else if (method === 'DELETE') {
        const i = actions.findIndex((a) => a.id === Number(path.split('/').at(-1)))
        if (i < 0 || actions[i].status !== 'queued') fail(config, '操作已开始或结束', 409)
        if (requestUrl.searchParams.get('rush') === '1') actions[i].rush = false
        else actions.splice(i, 1)
      }
      const manual = activeManualItems()
      const slots = data.recruitment.slots.map((s) =>
        data.recruitmentAccount.binding
          ? { ...s, version: 'preview-' + s.slot }
          : { slot: s.slot, state: 'unknown' }
      )
      const permits = createRecruitmentStatisticsPreview(
        {},
        undefined,
        data.recruitmentOptions
      ).inventory.items.find((i) => i.name === '招聘许可')
      function available(item, reserved) {
        if (item?.count == null) return null
        return { ...item, count: Math.max(0, item.count - reserved), reserved }
      }
      const stock = {
        hire: available(
          permits,
          actions.filter((a) => a.action === 'hire').length +
            manual.filter((i) => i.status === 'queued').length
        ),
        rush: available(
          data.recruitment.base?.expedited_permit,
          actions.filter((a) => a.action === 'rush' || a.rush).length
        )
      }
      return {
        status: 200,
        statusText: 'OK',
        data: clone({ actions, slots, manual, stock, errors: [] }),
        headers: { 'cache-control': 'no-store' },
        config
      }
    }
    function manualItemId(value) {
      if (!Number.isInteger(value) || value < 1) fail(config, '手动选择记录无效')
      const item = activeManualItems().find((row) => row.id === value)
      if (!item) fail(config, '找不到待处理的手动选择', 404)
      return item
    }
    if (path === '/recruitment/manual' && method === 'POST') {
      if (
        !body ||
        typeof body !== 'object' ||
        Array.isArray(body) ||
        !['id,tags', 'id,minutes,tags'].includes(Object.keys(body).sort().join(','))
      ) {
        fail(config, '请提供手动选择的 id 与 tags')
      }
      const tags = body.tags
      if (
        !Array.isArray(tags) ||
        tags.length < 1 ||
        tags.length > 3 ||
        tags.some((tag) => typeof tag !== 'string' || !tag) ||
        new Set(tags).size !== tags.length
      ) {
        fail(config, 'tag 选择无效')
      }
      const item = manualItemId(body.id)
      if (tags.some((tag) => !item.tags.includes(tag))) {
        fail(config, '所选 tag 不属于当前 tag 组')
      }
      const key = [...tags].sort().join('|')
      const combination = bestCombinationForTags(item.combinations, tags)?.combo
      if (!combination) fail(config, '所选 tag 组合没有保底干员')
      const defaultMinutes = combination.stars === 1 ? 230 : 540
      const minutes = body.minutes ?? defaultMinutes
      const timed = calculateRecruitCombinations(tags).find(
        (combo) => combo.durationMinutes === minutes && combo.tags.length === tags.length
      )
      if (minutes !== defaultMinutes && !timed) fail(config, '所选时长与标签不匹配')
      // 重复提交相同选择保持幂等，不更新时间。
      const unchanged =
        item.status === 'queued' &&
        item.duration_minutes === minutes &&
        [...(item.selected_tags || [])].sort().join('|') === key
      if (!unchanged) {
        item.selected_tags = [...tags]
        item.expected_star = minutes === defaultMinutes ? combination.stars : timed.guaranteedStars
        item.duration_minutes = minutes
        item.status = 'queued'
        item.updated_at = Date.now() / 1000
      }
      return {
        status: 200,
        statusText: 'OK',
        data: { item: clone(item), scheduled: true },
        headers: { 'cache-control': 'no-store' },
        config
      }
    }
    if (method === 'DELETE' && /^\/recruitment\/manual\/\d+$/.test(path)) {
      const item = manualItemId(Number(path.split('/').at(-1)))
      item.status = 'cancelled'
      item.updated_at = Date.now() / 1000
      return {
        status: 200,
        statusText: 'OK',
        data: { item: clone(item) },
        headers: { 'cache-control': 'no-store' },
        config
      }
    }
    const queueKind = requestUrl.searchParams.get('kind') || config.params?.kind
    if (
      path === '/maa-long-task-status' &&
      ['copilot', 'paradox'].includes(queueKind) &&
      ['GET', 'PATCH'].includes(method)
    ) {
      const queue = currentQueue(queueKind)
      if (method === 'PATCH') {
        if (
          !Number.isInteger(body?.index) ||
          body.index < 0 ||
          body.index >= queue.items.length ||
          typeof body.completed !== 'boolean'
        )
          fail(config, '作业状态无效')
        if (queue.queue_key !== body.queue_key || queue.items[body.index] !== body.expected)
          fail(config, '作业状态已变更，请刷新后重试', 409)
        queue.items[body.index] = body.completed ? 'completed' : 'pending'
      }
      return {
        status: 200,
        statusText: 'OK',
        data: clone(currentQueue(queueKind)),
        headers: {},
        config
      }
    }
    if (path === '/stage/event-rerun') {
      if (method === 'PATCH') {
        if (
          body?.event_key !== rerunStatus.event.key ||
          !rerunStatus.event.stages.some(({ code }) => code === body.stage) ||
          typeof body.completed !== 'boolean'
        )
          fail(config, '关卡状态无效')
        if ((rerunStatus.progress[body.stage] || 'pending') !== body.expected)
          fail(config, '关卡状态已变更，请刷新后重试', 409)
        delete rerunStatus.failure_reasons[body.stage]
        rerunStatus.retryable_failures = rerunStatus.retryable_failures.filter(
          (stage) => stage !== body.stage
        )
        if (body.completed) rerunStatus.progress[body.stage] = 'completed'
        else delete rerunStatus.progress[body.stage]
      }
      if (method === 'GET' || method === 'PATCH') {
        return { status: 200, statusText: 'OK', data: clone(rerunStatus), headers: {}, config }
      }
    }
    const reads = {
      '/conf': () => clone(data.config),
      '/basement-skill/operators': () => ({
        has_data: false,
        operators: [],
        base_conditions: { trade: 2, power: 2, reception: 3, dormLevel: 1 },
        message: '离线预览：无练度数据，推荐自动按满练度假设计算'
      }),
      '/network/settings': () => ({ ok: true, ...networkSettings }),
      '/config-profiles': profileList,
      '/shop': () => ['龙门币', '招聘许可', '赤金'],
      '/item': () => {
        const kind = config.params?.kind ?? requestUrl.searchParams.get('kind')
        if (kind === 'deer-fodder') {
          return Object.entries(workshopFormula)
            .filter(
              ([, { tab, apCost }]) =>
                tab === '基建材料' ||
                tab === '技巧概要' ||
                (tab === '精英材料' && [1, 2].includes(apCost))
            )
            .map(([name]) => name)
        }
        if (kind !== 'workshop-materials') return ['龙门币', '赤金', '源岩']
        return Object.entries(workshopFormula).map(
          ([name, { tab, output_name, costs, goldCost, output_count }]) => ({
            name,
            item: output_name ?? name,
            rarity: tab === '精英材料' ? (materialRarities.get(output_name) ?? null) : null,
            costs: costs ?? {},
            gold: goldCost ?? 0,
            count: output_count ?? 1
          })
        )
      },
      '/report/getReportData': () => clone(data.baseReport.report),
      '/report/getOrundumData': () => clone(data.baseReport.orundum),
      '/report/trading_history': () => clone(data.baseReport.trading),
      '/report/recycling_history': () => {
        const { today, mode } = data.recycling
        if (mode === 'error') fail(config, '回收站统计读取失败', 503)
        const history = previewRecyclingHistory(
          today,
          { ...Object.fromEntries(requestUrl.searchParams), ...config.params },
          mode === 'empty'
        )
        const sample = history.records.find((row) => row.id === 'preview-1')
        if (sample && mode === 'retry') sample.upload_status = 'failed'
        if (sample && mode === 'pending') {
          sample.upload_status = 'pending'
          data.recycling.mode = null
        }
        return history
      },
      '/skland/statistics': () =>
        previewSklandPayload(data.skland, {
          ...Object.fromEntries(requestUrl.searchParams),
          ...config.params
        }),
      '/skland/rewards': () => {
        const month = config.params?.month || requestUrl.searchParams.get('month')
        if (!month || month === sklandRewards.month) return clone(sklandRewards)
        if (month === previousMonth) return clone(previousSklandRewards)
        return { month, cached: false, pairs: [], warnings: [], earliest_month: previousMonth }
      },
      '/report/order-candles': () => {
        try {
          return previewOrderCandles(data, {
            ...Object.fromEntries(requestUrl.searchParams),
            ...config.params
          })
        } catch {
          fail(config, '订单记录查询参数无效')
        }
      },
      '/report/restore-trading-history': () => '离线示例：分析已有订单记录完成',
      '/report/recycling_settings': () => clone(data.incomeSettings),
      '/recruitment/overview': () => {
        const value = clone(data.recruitment)
        if (value && !data.recruitmentAccount.binding) {
          value.slots = [1, 2, 3, 4].map((slot) => ({
            slot,
            state: 'unknown',
            observed_at: null,
            tags: null
          }))
        }
        return value
      },
      '/recruitment/account': () => clone(data.recruitmentAccount),
      // 只返回 active 行，与后端 GET /recruitment/manual 的过滤一致。
      '/recruitment/manual': () => ({
        generated_at: data.recruitmentManual.generated_at,
        items: clone(activeManualItems())
      }),
      '/recruitment/events': () => {
        try {
          return createRecruitmentEventsPreview(
            { ...Object.fromEntries(requestUrl.searchParams), ...config.params },
            undefined,
            data.recruitmentOptions
          )
        } catch (error) {
          fail(config, error.message)
        }
      },
      '/recruitment/tag-groups': () =>
        createRecruitmentTagGroupsPreview(
          { ...Object.fromEntries(requestUrl.searchParams), ...config.params },
          data.recruitmentOptions
        ),
      '/recruitment/statistics': () => {
        const value = createRecruitmentStatisticsPreview(
          { ...Object.fromEntries(requestUrl.searchParams), ...config.params },
          undefined,
          data.recruitmentOptions
        )
        if (!data.recruitmentOptions.empty && !data.recruitmentAccount.binding) {
          value.rewards = createUnboundRecruitmentRewardsPreview()
          value.office = emptyStatistics().office
        }
        return value
      },
      // 离线示例仅提供默认预设，不读取 MAA 文件或建立连接。
      '/maa-conn-preset': () => ['General', 'MowerBridge'],
      '/maa-event-shop': () => ({
        shops: [],
        reruns: [
          { id: 'act56sre', name: '星星不愿入睡', end_ts: null },
          { id: 'act55sre', name: '时间啊，向前！', end_ts: null },
          { id: 'act52sre', name: '昨日海', end_ts: null }
        ],
        ended_reruns: [],
        now: Math.floor(Date.now() / 1000)
      }),
      '/maa-paradox': () => ({ scripts: clone(copilotLibraries.paradox) }),
      '/maa-copilot': () => ({ scripts: clone(copilotLibraries.copilot) }),
      '/sss-copilot': () => ({
        scripts: [
          {
            id: 'a'.repeat(64),
            stage_name: '保全关卡 1',
            title: '示例作业一',
            details: '离线预览示例，请在游戏中准备编队。',
            operators: [{ name: '棘刺', skill: 3 }]
          },
          {
            id: 'b'.repeat(64),
            stage_name: '保全关卡 2',
            title: '示例作业二',
            details: '可为此项单独选择关卡、导能单元和次数。',
            operators: []
          }
        ]
      }),
      '/operator': () => [
        '能天使',
        '德克萨斯',
        '拉普兰德',
        '菲亚梅塔',
        '推进之王',
        '桃金娘',
        '白面鸮',
        '赫默'
      ],
      '/status': () => {
        const now = new Date()
        return {
          status: data.status,
          host_clock: {
            weekday: (now.getDay() + 6) % 7,
            minute_of_day: now.getHours() * 60 + now.getMinutes()
          },
          deployment: 'release',
          auto_start_handled: true,
          desktop_startup_handled: true,
          ai_assistant_enabled: false,
          updates_enabled: true,
          plan_condition: []
        }
      },
      // 游戏日按 UTC+4 计算，即北京时间凌晨 4 点开始新的一天；示例覆盖三种记录状态。
      '/daily-status': () => ({
        game_day: new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Dubai' }),
        source: data.status === 'running' ? 'live' : 'saved',
        activities: clone(data.activities),
        records:
          data.status === 'stopped'
            ? {}
            : {
                skland: 'pending',
                mail: 'done',
                event_sign_in: 'pending',
                report: 'done',
                visit_friend: 'attempted',
                maa_credit_fight: 'pending',
                maa_recruit: 'done',
                maa_orundum: 'done',
                maa_mining: 'pending',
                maa_specialaccess: 'pending',
                maa_signinevent: 'pending'
              }
      }),
      '/software-update/info': () => ({
        ok: true,
        version: softwareVersion,
        deployment: 'release',
        platform: 'win32',
        channels: clone(softwareChannels),
        settings: clone(softwareSettings),
        last_check: clone(softwareLastCheck),
        blockers: [],
        instances: [{ name: '离线预览', running: true }],
        force_supported: false,
        manual_supported: true,
        manual_ota_supported: true,
        rollback_supported: false,
        component_updates: [],
        releases_url: 'https://github.com/ArkMowers/arknights-mower/releases'
      }),
      '/software-update/status': () => ({
        ok: true,
        status: 'idle',
        last_check: clone(softwareLastCheck)
      }),
      '/device/status': () => ({
        host_platform: 'windows',
        active: data.status === 'running',
        status: data.status === 'running' ? 'running' : 'closed',
        serial: '',
        readiness: null,
        preparation: null,
        error: null,
        preflight: unavailableDevicePreview(),
        managed_instance_presets: []
      }),
      '/device/performance-test': () => ({
        status: 'idle',
        id: null,
        message: '离线预览仅展示性能测试状态，不能连接设备或执行测试。'
      }),
      '/task': () => (data.status === 'running' ? clone(data.tasks) : []),
      '/plan': () => clone(data.plan),
      '/rescue-plan': () => clone(data.plan),
      '/weekly-plans': () => {
        const active = ensureWeeklyPlans()
        return {
          plans: Object.keys(weeklyPlans),
          active,
          growth_chip_farming: growthChipFarming === null ? {} : { 默认: growthChipFarming },
          inventory_config: clone(weeklyPlanInventory[active] ?? emptyInventory()),
          ...weeklyPlanMetadata()
        }
      },
      '/stage/latest-activity': () => clone(previewEventStages),
      '/stage/orundum-efficiency': () => ({ 'XS-5': 0.7 }),
      '/stage/inventory-rules': () => ({
        stages: previewStageDrops.map(([code, ...names]) => ({
          value: code,
          label: `${code}：${names.join('、')}`,
          code,
          activity: false,
          materials: names.map((name) => ({ id: name, name }))
        })),
        items: [],
        inventory: {},
        inventory_updated_at: null,
        activity_ratio_suggestion: null
      }),
      '/getwatermark': () => '离线预览 · 示例数据',
      '/resource-version': () => {
        const local = String(config.params?.local ?? requestUrl.searchParams.get('local')) === '1'
        return {
          current_version: 'v2026.10.17',
          current_display: '资源预览 · 当前',
          ...(local
            ? {}
            : {
                remote_version: 'v2026.10.20',
                remote_display: '资源预览 · 可更新',
                update_available: true
              })
        }
      },
      '/resource/status': () => ({ ok: true, job: { status: 'idle' } }),
      '/update-notice': () => ({ should_show: false }),
      '/crash-recovery/status': () => ({ active: false }),
      '/process-control/info': () => ({
        ok: true,
        supported: true,
        running: data.status === 'running',
        name: '离线预览',
        message: '离线预览仅展示当前实例状态与操作确认，不能重启或结束真实进程。'
      }),
      '/ui-state/log-layout': () => clone(data.layout),
      '/gui/sidebar': () => ({ sidebar: clone(data.sidebar) }),
      '/gui/depot': () => ({ depot: clone(data.depotPreferences) }),
      '/gui/skland': () => ({ skland: clone(data.sklandPreferences) }),
      '/gui/appearance': () => ({
        ...clone(data.appearance),
        ...previewDecorations(data.appearance)
      }),
      '/db-admin/stats': () => ({ log: 64, task: 5 }),
      '/diagnostics/errors': () => ({ events: [] }),
      '/diagnostics/timeline': () => {
        const at = Number(config.params?.at ?? requestUrl.searchParams.get('at'))
        const logs = data.logs.filter((entry) => Math.abs(entry.at - at) <= 300000)
        return {
          logs: logs.map((entry) => ({
            time: entry.t.split(',')[0],
            message: `${entry.t} preview:1 ${entry.level} preview: ${entry.msg}`,
            screenshot: diagnosticFrames.get(entry.at)
          })),
          screenshots: logs.flatMap(({ at }) => diagnosticFrames.get(at) ?? []),
          truncated: false
        }
      },
      '/screenshot/latest': () =>
        data.status === 'stopped' ? new Blob([]) : new Blob([screenshot], { type: 'image/svg+xml' })
    }
    if (path.startsWith('/config-profiles') && method !== 'GET' && data.status === 'running')
      fail(config, '请先停止 Mower 后操作示例配置', 423)
    if (method === 'GET' && reads[path]) result = reads[path]()
    else if (method === 'POST' && path === '/weekly-plans/active') {
      const source = ensureWeeklyPlans()
      const key = typeof body?.active === 'string' ? body.active.trim() : ''
      if (!key) fail(config, '周计划方案不能为空', 400)
      if (body.create_only === true && Object.hasOwn(weeklyPlans, key)) {
        const message = '同名方案已存在'
        throw new AxiosError(message, 'ERR_PREVIEW_OPERATION', config, undefined, {
          status: 409,
          data: { error: 'weekly_plan_already_exists', message },
          config
        })
      }
      if (body.source_inventory_config)
        weeklyPlanInventory[source] = clone(body.source_inventory_config)
      // 带计划时保存为该方案（新方案以当前计划为底）；不带计划时切换到已有方案。
      if (Array.isArray(body.plan)) {
        weeklyPlans[key] = clone(body.plan)
        if (body.inventory_config) weeklyPlanInventory[key] = clone(body.inventory_config)
      } else if (!weeklyPlans[key]) fail(config, '方案不存在', 400)
      if (key !== source) delete weeklyPlanSwitchTimes[source]
      data.config.maa_weekly_plan_active = key
      data.config.maa_weekly_plan = clone(weeklyPlans[key])
      result = {
        active: key,
        plan: clone(weeklyPlans[key]),
        inventory_config: clone(weeklyPlanInventory[key] ?? emptyInventory()),
        ...weeklyPlanMetadata()
      }
    } else if (method === 'POST' && path === '/weekly-plans/activity-fallback') {
      ensureWeeklyPlans()
      const source = typeof body?.source === 'string' ? body.source.trim() : ''
      const target = typeof body?.target === 'string' ? body.target.trim() : ''
      if (!weeklyPlans[source] || (target && (!weeklyPlans[target] || target === source)))
        fail(config, 'Invalid activity fallback plan binding', 400)
      if (target) weeklyPlanFallbacks[source] = target
      else delete weeklyPlanFallbacks[source]
      if (body.switch_time === null || !target) delete weeklyPlanSwitchTimes[source]
      else if (Number.isFinite(body.switch_time)) weeklyPlanSwitchTimes[source] = body.switch_time
      result = weeklyPlanMetadata()
    } else if (method === 'POST' && path === '/growth-chip-farming') {
      const { plan_key, enabled, filter_stage_by_availability } = body || {}
      if (plan_key !== '默认') fail(config, '请选择要设置芯片刷取的周计划', 400)
      growthChipFarming = enabled ? filter_stage_by_availability : null
      result = { plan_key, enabled }
    } else if (method === 'POST' && path === '/skland/rewards/refresh') {
      sklandRewards = {
        ...sklandRewards,
        cached: true,
        pairs: previewSklandMonthlyRewards(data.skland)
      }
      result = clone(sklandRewards)
    } else if (
      method === 'GET' &&
      previewFramePaths.has(path.slice('/screenshots/'.length)) &&
      path.startsWith('/screenshots/')
    ) {
      result = new Blob([screenshot], { type: 'image/svg+xml' })
    } else if (method === 'GET' && path === '/config-profiles/export') {
      const writer = new ZipWriter(new BlobWriter('application/zip'), {
        useWebWorkers: false,
        level: 0
      })
      await writer.add('config/conf.yml', new TextReader(JSON.stringify(data.config)))
      await writer.add('config/plan.json', new TextReader(JSON.stringify(data.plan)))
      result = await writer.close()
    } else if (method === 'POST' && path === '/config-profiles')
      result = create(config, body?.name, defaults, body?.inherit || [])
    else if (method === 'POST' && path === '/config-profiles/import') {
      const file = body?.get?.('backup')
      if (!(file instanceof Blob) || file.size > 16 * 1024 * 1024)
        fail(config, '请选择小于 16 MB 的离线预览 ZIP')
      let imported, selected
      const reader = new ZipReader(new BlobReader(file), { useWebWorkers: false })
      try {
        const entries = await reader.getEntries()
        if (entries.length > 1024) throw new Error('too many entries')
        const texts = {}
        for (const entry of entries) {
          if (['config/conf.yml', 'config/plan.json'].includes(entry.filename)) {
            if (entry.uncompressedSize > 16 * 1024 * 1024) throw new Error('oversized entry')
            texts[entry.filename] = await entry.getData(new TextWriter())
          }
        }
        imported = {
          config: JSON.parse(texts['config/conf.yml']),
          plan: JSON.parse(texts['config/plan.json'])
        }
        selected = JSON.parse(body.get('keep') || '[]')
        if (!imported.config || !imported.plan) throw new Error('missing preview configuration')
      } catch {
        fail(config, '离线预览仅支持导入本预览导出的 ZIP；真实配置请在 Mower 中导入')
      } finally {
        await reader.close()
      }
      result = create(config, body.get('name'), imported, selected)
    } else if (method === 'POST' && /^\/config-profiles\/[^/]+\/activate$/.test(path)) {
      const id = path.split('/')[2]
      if (!snapshots[id]) fail(config, '找不到所选示例配置')
      result = activate(config, id, snapshots[id], body?.keep || [])
    } else if (method === 'PATCH' && /^\/config-profiles\/[^/]+$/.test(path)) {
      const profile = profiles.find((item) => item.id === path.split('/')[2])
      if (!profile) fail(config, '找不到所选示例配置')
      if (typeof body?.name !== 'string' || !body.name.trim() || body.name.trim().length > 64)
        fail(config, '请输入 1 至 64 个字符的配置名称')
      if (
        profiles.some(
          (item) => item !== profile && item.name.toLowerCase() === body.name.trim().toLowerCase()
        )
      )
        fail(config, '已存在同名配置')
      profile.name = body.name.trim()
      result = profileList()
    } else if (method === 'POST' && path === '/admin/mumu-ads') {
      try {
        result = mumuAds(body.action)
      } catch (error) {
        fail(config, error.message)
      }
    } else if (method === 'POST' && path === '/device/preflight')
      result = unavailableDevicePreview()
    else if (method === 'PATCH' && path === '/conf') result = clone(merge(data.config, body))
    else if (method === 'POST' && path === '/plan') result = { ok: true }
    else if (method === 'POST' && path === '/ui-state/log-layout')
      result = clone(merge(data.layout, body))
    else if (method === 'PUT' && path === '/gui/sidebar') {
      data.sidebar = clone(body.sidebar)
      result = { sidebar: clone(data.sidebar) }
    } else if (method === 'PUT' && path === '/gui/skland') {
      result = { skland: clone(merge(data.sklandPreferences, body.skland)) }
    } else if (method === 'PUT' && path === '/gui/depot') {
      const groups = ['favorites', 'view', 'baseline']
      if (
        !body ||
        typeof body !== 'object' ||
        Array.isArray(body) ||
        Object.keys(body).some((key) => !['depot', 'migrate'].includes(key)) ||
        (Object.hasOwn(body, 'migrate') && body.migrate !== true) ||
        !body.depot ||
        typeof body.depot !== 'object' ||
        Array.isArray(body.depot) ||
        Object.keys(body.depot).length === 0 ||
        Object.keys(body.depot).some((key) => !groups.includes(key))
      )
        fail(config, '仓库偏好无效')
      if (!body.migrate || data.depotPreferences === null) {
        data.depotPreferences = {
          favorites: [],
          view: clone(DEFAULT_VIEW_PREFS),
          baseline: clone(DEFAULT_BASELINE_CONFIG),
          ...data.depotPreferences,
          ...clone(body.depot)
        }
      }
      result = { depot: clone(data.depotPreferences) }
    } else if (method === 'POST' && path === '/report/recycling_history/preview-1/retry') {
      if (data.recycling.mode !== 'retry') fail(config, '这条记录无需重试', 409)
      data.recycling.mode = 'pending'
      result = { upload_status: 'pending' }
    } else if (method === 'PUT' && path === '/report/recycling_settings') {
      data.incomeSettings = { ...body, base_algorithm_saved: true }
      result = clone(data.incomeSettings)
    } else if (method === 'PUT' && path === '/gui/appearance') {
      const navigationOrders = ['task_navigation_order', 'settings_navigation_order']
      const choices = {
        software_version_display: ['version', 'channel'],
        software_version_language: ['zh', 'en'],
        watermark_visible: [true, false],
        task_settings_layout: ['checklist', 'waterfall'],
        configuration_layout: ['separate', 'combined'],
        base_report_mode: ['standard', 'stock'],
        halloween_mode: ['auto', 'on', 'off'],
        christmas_mode: ['auto', 'on', 'off'],
        task_queue_display: ['portraits', 'names']
      }
      if (!body || typeof body !== 'object' || Array.isArray(body)) fail(config, '外观配置无效')
      const changes = { ...body }
      delete changes.watermark_confirmation
      if (
        Object.keys(changes).length === 0 ||
        Object.entries(changes).some(([key, value]) => {
          if (key === 'running_log_layout') return !isValidRunningLogLayout(value)
          if (key === 'task_settings_favorites') return !validLegacySettingsFavorites(value)
          if (navigationOrders.includes(key)) return !validNavigationOrder(value)
          if (key === 'configuration_navigation_width')
            return value !== null && !(Number.isInteger(value) && value >= 160 && value <= 640)
          return !Object.hasOwn(choices, key) || !choices[key].includes(value)
        }) ||
        (Object.hasOwn(body, 'watermark_confirmation') && body.watermark_visible !== false) ||
        (body.watermark_visible === false &&
          body.watermark_confirmation !== '反馈问题时务必说明具体版本')
      )
        fail(config, '外观配置无效')
      for (const key of Object.keys(changes)) {
        if (navigationOrders.includes(key)) {
          changes[key] = { groups: changes[key].groups ?? [], entries: changes[key].entries ?? [] }
        }
      }
      if (changes.halloween_mode === 'on' && changes.christmas_mode === 'on')
        fail(config, '一次只能开启一个节日装饰')
      if ('halloween_mode' in changes || 'christmas_mode' in changes)
        Object.assign(changes, previewDecorations(data.appearance, changes))
      Object.assign(data.appearance, clone(changes))
      result = clone(changes)
    } else if (method === 'POST' && path === '/network/settings') {
      if (!body || typeof body.http_proxy !== 'string' || typeof body.github_proxy !== 'string')
        fail(config, '请提供完整的网络代理设置')
      if ('github_token' in body) {
        if (typeof body.github_token !== 'string') fail(config, 'GitHub Token 必须是字符串')
        networkSettings.github_token = body.github_token.trim()
      }
      networkSettings.http_proxy = body.http_proxy.trim().replace(/\/+$/, '')
      const githubProxy = body.github_proxy.trim().replace(/\/+$/, '')
      networkSettings.github_proxy = githubProxy ? `${githubProxy}/` : ''
      result = { ok: true, ...networkSettings }
    } else if (method === 'POST' && path === '/network/test') {
      result = {
        ok: true,
        settings: clone(networkSettings),
        results: [
          {
            label: 'GitHub 文件下载',
            ok: true,
            message: '离线预览 · 仅展示连接测试示例结果，未连接外网。',
            elapsed_ms: 128
          }
        ]
      }
    } else if (method === 'POST' && path === '/software-update/settings') {
      if (!body || typeof body !== 'object') fail(config, '请提供软件更新设置')
      if (
        body.channel !== undefined &&
        !softwareChannels.some((channel) => channel.value === body.channel)
      )
        fail(config, '未知更新渠道')
      for (const key of ['background', 'auto_check', 'auto_update']) {
        if (body[key] !== undefined && typeof body[key] !== 'boolean')
          fail(config, '更新开关必须是布尔值')
      }
      for (const key of Object.keys(softwareSettings)) {
        if (body[key] !== undefined) softwareSettings[key] = body[key]
      }
      if (softwareSettings.auto_update) softwareSettings.auto_check = true
      result = { ok: true, settings: clone(softwareSettings) }
    } else if (method === 'POST' && path === '/software-update/check') {
      if (!softwareChannels.some((channel) => channel.value === body?.channel))
        fail(config, '未知更新渠道')
      softwareLastCheck = softwareCheck(body.channel)
      result = clone(softwareLastCheck)
    } else if (method === 'POST' && path === '/software-update/auto-check') {
      if (softwareSettings.auto_check) softwareLastCheck = softwareCheck(softwareSettings.channel)
      result = { ok: true, update_available: softwareLastCheck.available }
    } else {
      const response = {
        status: 405,
        data: { message: `离线预览未提供此操作：${method} ${path}` },
        config
      }
      throw new AxiosError(
        response.data.message,
        'ERR_PREVIEW_OPERATION',
        config,
        undefined,
        response
      )
    }
    return { status: 200, statusText: 'OK', data: result, headers: {}, config }
  }
}

export function previewWebSocket(logs, latency = 0) {
  const entries = Array.isArray(logs) ? logs : []
  const textOf = (entry) =>
    typeof entry === 'string' ? entry : [entry.t, entry.level, entry.msg].filter(Boolean).join(' ')
  return class PreviewWebSocket extends EventTarget {
    static CONNECTING = 0
    static OPEN = 1
    static CLOSING = 2
    static CLOSED = 3
    constructor(url) {
      super()
      this.url = url
      this.readyState = 0
      this.protocol = ''
      this.timer = setTimeout(() => {
        this.readyState = 1
        const open = new Event('open')
        this.dispatchEvent(open)
        this.onopen?.(open)
        if (new URL(url, 'ws://mower-preview.invalid').pathname === '/log') {
          const payload = { type: 'log', data: entries.map(textOf).join('\n') }
          const records = entries.filter((entry) => entry && typeof entry === 'object')
          if (records.length) payload.records = records
          const message = new MessageEvent('message', {
            data: JSON.stringify(payload)
          })
          this.dispatchEvent(message)
          this.onmessage?.(message)
        }
      }, 10 + latency)
    }
    send() {}
    close() {
      clearTimeout(this.timer)
      this.readyState = 3
      const event = new Event('close')
      this.dispatchEvent(event)
      this.onclose?.(event)
    }
  }
}

// latency 让每个接口和日志连接都晚这么多毫秒才响应，用来查看启动各阶段的样子。
export function installPreviewBackend(config, target = window, { latency = 0, idle = false } = {}) {
  // ?manual=0 关闭待处理示例，?empty=1 使用空示例；其余查询参数保持原样。
  const options = previewRecruitmentOptions(target.location?.search || '')
  const data = createPreviewData(config, options)
  // 未开始示例：已停止，没有日志、截图、任务列表和今日任务记录，用来查看未开始的运行日志页。
  if (idle) {
    data.status = 'stopped'
    data.logs.length = 0
  }
  const requests = []
  const adapter = createPreviewAdapter(data, requests)
  axios.defaults.adapter =
    latency > 0
      ? async (request) => {
          await new Promise((resolve) => setTimeout(resolve, latency))
          return adapter(request)
        }
      : adapter
  target.WebSocket = previewWebSocket(data.logs, latency)
  target.fetch = async () => {
    throw new Error('离线预览已停用网络请求')
  }
  target.XMLHttpRequest = class {
    open() {
      throw new Error('离线预览已停用网络请求')
    }
  }
  const state = {
    protocol: 'mower-window-shell-v1',
    state: 'normal',
    maximized: false,
    minimized: false,
    width: target.innerWidth,
    height: target.innerHeight
  }
  const updateState = (maximized) => {
    Object.assign(state, { state: maximized ? 'maximized' : 'normal', maximized })
    target.dispatchEvent(new CustomEvent('mower-window-state', { detail: { ...state } }))
    return true
  }
  const closePreference = {
    choice: 'tray',
    remember: false,
    tray_enabled: config.webview?.tray !== false
  }
  let launchMode = 'last'
  const previewBridge = {
    api: {
      get_platform: async () => ({
        protocol: state.protocol,
        platform: 'windows',
        event: 'mower-window-state'
      }),
      get_window_state: async () => ({ ...state }),
      get_close_preference: async () => ({ ...closePreference }),
      set_close_preference: async (choice, remember) => {
        if (!['tray', 'exit'].includes(choice) || typeof remember !== 'boolean')
          throw new Error('关闭窗口设置无效')
        if (choice === 'tray' && !closePreference.tray_enabled) throw new Error('托盘图标未启用')
        Object.assign(closePreference, { choice, remember })
        return true
      },
      get_window_launch_mode: async () => launchMode,
      set_window_launch_mode: async (mode) => {
        if (!['last', 'normal', 'maximized'].includes(mode)) throw new Error('窗口启动状态设置无效')
        launchMode = mode
        return true
      },
      minimize: async () => true,
      maximize: async () => updateState(true),
      restore: async () => updateState(false),
      close: async () => true,
      start_resize: async () => true,
      start_move: async () => true,
      mark_ready: async () => true
    }
  }
  const nativePreview =
    new URLSearchParams(target.location?.search || '').get('native_preview') === '1'
  if (!nativePreview && !target.pywebview?.api) target.pywebview = previewBridge
  target.__MOWER_PREVIEW__ = { data, requests }
  return data
}
