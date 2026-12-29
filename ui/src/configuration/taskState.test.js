import { ticketFields } from './maaRewards'
import { reactive } from 'vue'
import { describe, expect, it } from 'vitest'
import { configurationContext } from './catalog'
import {
  effectiveLongTaskWindows,
  getMaaRewardSelection,
  longTaskDaySegments,
  maaRewardFields,
  readinessIssues,
  setTaskEnabled,
  taskIssues,
  taskState,
  taskStatus,
  taskSummary,
  taskTiming,
  taskUsesMaa
} from './taskState'

const switches = [
  ['base', 'automatic_rescue_enable'],
  ['clue', 'enable_party'],
  ['training', 'enable_mastery'],
  ['trust', 'trust_rotation_enable'],
  ['skland', 'skland_enable'],
  ['mail', 'check_mail_enable'],
  ['event-sign-in', 'event_sign_in_enable'],
  ['report', 'report_enable'],
  ['recruit', 'recruit_enable'],
  ['depot', 'maa_depot_enable'],
  ['visit', 'visit_friend_enable'],
  ['credit-fight', 'maa_credit_fight'],
  ['shop', 'maa_mall_enable'],
  ['stage-plan', 'stage_plan_enable']
]
const direct = configurationContext({ runtime_platform: 'win32' })

describe('task switches', () => {
  it.each(switches)('%s edits only its existing field %s', (id, field) => {
    const config = reactive({ [field]: false, enable_crafting: true, unrelated: 'kept' })
    expect(taskState(config, id)).toMatchObject({ switchable: true, enabled: false })
    expect(setTaskEnabled(config, id, true)).toBe(true)
    expect(config).toEqual({ [field]: true, enable_crafting: true, unrelated: 'kept' })
    expect(taskState(config, id).enabled).toBe(true)
  })

  it('keeps the numeric long task switch and writes the event shop setting in place', () => {
    const config = reactive({
      maa_rg_enable: 0,
      maa_event_shop: { enable: false, blacklist: ['家具零件'] }
    })
    setTaskEnabled(config, 'long', true)
    setTaskEnabled(config, 'event-shop', true)
    expect(config.maa_rg_enable).toBe(1)
    expect(config.maa_event_shop).toEqual({ enable: true, blacklist: ['家具零件'] })
    setTaskEnabled(config, 'long', false)
    expect(config.maa_rg_enable).toBe(0)
  })

  it('shows selected reruns even when the global product blacklist is empty', () => {
    const config = { maa_event_shop: { blacklist: [], rerun_blacklist: ['act47sre'] } }
    expect(taskSummary(config, 'event-shop')).toBe('复刻设置 1 期')
    config.maa_event_shop.blacklist.push('赤金')
    expect(taskSummary(config, 'event-shop')).toBe('黑名单 1 项 · 复刻设置 1 期')
  })

  it('treats MAA rewards as one switch over the six reward choices', () => {
    const config = reactive(Object.fromEntries(maaRewardFields.map((key) => [key, false])))
    config.maa_recruit = true
    expect(getMaaRewardSelection(config)).toEqual({ count: 1, checked: false, indeterminate: true })
    expect(taskState(config, 'rewards')).toMatchObject({ enabled: true, indeterminate: true })
    setTaskEnabled(config, 'rewards', true)
    expect(maaRewardFields.every((key) => config[key] === true)).toBe(true)
    setTaskEnabled(config, 'rewards', false)
    expect(maaRewardFields.every((key) => config[key] === false)).toBe(true)
    expect(taskState(config, 'rewards').enabled).toBe(false)
  })

  it('requires an explicit selection to spend tickets and clears it on disable', () => {
    const config = reactive(Object.fromEntries(ticketFields.map((key) => [key, false])))
    expect(taskIssues(config, 'rewards')).toEqual([])
    setTaskEnabled(config, 'rewards', true)
    expect(ticketFields.every((key) => !config[key])).toBe(true)
    setTaskEnabled(config, 'rewards', false)
    config.maa_yellow_ticket_module_data_block = true
    expect(taskState(config, 'rewards').enabled).toBe(true)
    expect(taskSummary(config, 'rewards')).toBe('已选 1/12 项')
    expect(taskIssues(config, 'rewards')[0].fix).toBe('maa-path')
    expect(taskIssues(config, 'rewards', { managed: true })).toEqual([])
    expect(taskIssues(config, 'rewards', { android: true })).toEqual([])
    setTaskEnabled(config, 'rewards', false)
    expect(config.maa_yellow_ticket_module_data_block).toBe(false)
    expect(taskState(config, 'rewards').enabled).toBe(false)
  })

  it('has no switch for run orders and workshop entries', () => {
    const config = reactive({
      workshop_manual_settings: [{ enabled: true }, { enabled: false }]
    })
    expect(taskState(config, 'runorder')).toMatchObject({ switchable: false, status: '随排班' })
    expect(taskState(config, 'workshop')).toMatchObject({ switchable: false, status: '1/2 条' })
    expect(setTaskEnabled(config, 'runorder', false)).toBe(false)
    expect(setTaskEnabled(config, 'workshop', true)).toBe(false)
    expect(config.workshop_manual_settings).toEqual([{ enabled: true }, { enabled: false }])
  })

  it('cannot enable mastery while automatic crafting is off', () => {
    const config = reactive({ enable_mastery: false, enable_crafting: false })
    expect(taskState(config, 'training')).toMatchObject({
      disabled: true,
      blockedReason: '需先在养成规划中开启自动合成'
    })
    expect(setTaskEnabled(config, 'training', true)).toBe(false)
    expect(config.enable_mastery).toBe(false)
    expect(taskIssues(config, 'training', direct)[0]).toMatchObject({
      action: { to: '/mastery-recommendation' }
    })
  })
})

describe('task summaries', () => {
  it('describe what each task does with the saved configuration', () => {
    const config = {
      run_order_delay: 8,
      run_order_grandet_mode: { enable: true },
      leifeng_mode: true,
      clue_message_board_enable: false,
      trust_rotation_interval: 24,
      trust_rotation_prefer_low: true,
      trust_rotation_threshold: 100,
      recruitment_permit: 30,
      recruit_auto_5: 2,
      credit_fight: { squad: 2 },
      credit_shop_value_threshold: 0.045,
      maa_mall_buy: ['招聘许可'],
      maa_long_task_type: 'rogue',
      maa_long_task_weekly_windows: [
        { start: '0:00', end: '8:00', weekdays: [0, 1] },
        { start: '12:00', end: '13:00', weekdays: [] }
      ],
      skland_info: [
        {
          account: 'a',
          password: 'example',
          cultivate_select: false,
          endfield_isCheck: true,
          sign_in_endfield_official: true
        }
      ]
    }
    expect(taskSummary(config, 'runorder')).toBe('提前 8 分钟进站 · 葛朗台跑单')
    expect(taskSummary({ run_order_grandet_mode: { enable: false } }, 'runorder')).toBe(
      '无人机跑单'
    )
    expect(taskSummary(config, 'clue')).toBe('雷锋模式')
    expect(taskSummary(config, 'trust')).toBe('优先信赖低于 100% 的干员')
    expect(taskSummary(config, 'recruit')).toBe('三星阈值 30 张 · 五星手动选择')
    expect(taskSummary(config, 'credit-fight')).toBe('第二编队')
    expect(taskSummary(config, 'shop')).toBe('二电 0.045 · 优先 1 项')
    expect(taskSummary({ credit_shop_value_threshold: 0.032 }, 'shop')).toBe('三电带线索号 0.032')
    expect(taskSummary({ credit_shop_value_threshold: 0.05 }, 'shop')).toBe('性价比阈值 0.05')
    expect(taskSummary(config, 'long')).toBe('集成战略 (MAA)')
    expect(taskSummary(config, 'skland')).toBe('1/1 个账号签到')
    expect(taskSummary(config, 'depot')).toBe('第一个森空岛账号的B服')
    expect(taskSummary({ workshop_manual_settings: [] }, 'workshop')).toBe('尚未添加加工配置')
    expect(
      taskSummary(
        {
          workshop_manual_settings: [
            { operator: '年', enabled: true },
            { operator: '九色鹿', enabled: false }
          ]
        },
        'workshop'
      )
    ).toBe('年合成材料')
  })

  it('names the stages planned for the current game day', () => {
    // 2026-11-26 10:00 北京时间是周四，周计划下标为 3。
    const now = new Date('2026-11-26T02:00:00Z')
    const plan = Array.from({ length: 7 }, () => ({ stage: [] }))
    plan[3] = { stage: ['1-7', 'CE-6', 'LS-6'] }
    expect(taskSummary({ maa_weekly_plan: plan }, 'stage-plan', now)).toBe(
      '今天 1-7、龙门币 等 3 关'
    )
    plan[3] = { stage: [] }
    expect(taskSummary({ maa_weekly_plan: plan }, 'stage-plan', now)).toBe('今天未安排关卡')
    expect(taskSummary({ maa_weekly_plan: [] }, 'stage-plan', now)).toBe('尚未设置周计划')
  })
})

describe('task timing', () => {
  it('states when each task runs and who runs it', () => {
    const config = { maa_gap: 3, recruit_gap: 4.5, trust_rotation_interval: 24 }
    expect(taskTiming(config, 'runorder')).toMatchObject({ cadence: '订单完成前', runner: 'Mower' })
    expect(taskTiming(config, 'mail')).toMatchObject({ cadence: '每个游戏日一次' })
    expect(taskTiming(config, 'credit-fight')).toMatchObject({
      cadence: '每个游戏日一次',
      runner: 'MAA'
    })
    // 刷理智与仓库读取跟随日常任务间隔；间隔在任务里直接修改，不再链接到设置。
    expect(taskTiming(config, 'stage-plan')).toMatchObject({
      cadence: '每 3 小时',
      note: '日常任务间隔',
      runner: 'MAA'
    })
    expect(taskTiming(config, 'stage-plan').to).toBeUndefined()
    expect(taskTiming({ ...config, stage_plan_runner: 'mower' }, 'stage-plan').runner).toBe('Mower')
    expect(taskTiming(config, 'depot').cadence).toBe('每 3 小时')
    expect(taskTiming(config, 'recruit').cadence).toBe('每 4.5 小时')
    expect(taskTiming(config, 'trust').cadence).toBe('每 24 小时')
    expect(taskTiming({ recruit_gap: false }, 'recruit').cadence).toBe('间隔未设置')
  })

  it('summarizes long-task windows and their runners', () => {
    const windows = (list) => ({ maa_long_task_type: 'sf', maa_long_task_weekly_windows: list })
    expect(
      taskTiming(windows([{ start: '1:00', end: '7:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }]), 'long')
    ).toMatchObject({ cadence: '每天 1:00–7:00', runner: 'Mower' })
    expect(
      taskTiming(windows([{ start: '22:00', end: '2:00', weekdays: [5, 6] }]), 'long').cadence
    ).toBe('每周 2 天 · 22:00–次日 2:00')
    expect(
      taskTiming(windows([{ start: '0:00', end: '0:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }]), 'long')
        .cadence
    ).toBe('全天')
    const mixed = windows([
      { start: '1:00', end: '3:00', weekdays: [0] },
      { start: '4:00', end: '6:00', weekdays: [0], task_type: 'rogue' }
    ])
    expect(taskTiming(mixed, 'long')).toMatchObject({ cadence: '2 个时段', runner: 'MAA 与 Mower' })
    expect(taskTiming(windows([]), 'long').cadence).toBe('未选执行时段')
  })

  it('reads former daily windows as every day until a weekly plan is saved', () => {
    expect(
      effectiveLongTaskWindows({
        maa_rg_sleep_max: '08:05',
        maa_rg_sleep_min: '11:00',
        maa_long_task_extra_windows: [{ start: '22:00', end: '2:00' }]
      })
    ).toEqual([
      { start: '08:05', end: '11:00', weekdays: [0, 1, 2, 3, 4, 5, 6] },
      { start: '22:00', end: '2:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }
    ])
    expect(effectiveLongTaskWindows({ maa_long_task_weekly_windows: [] })).toEqual([])
  })

  it('places windows on the day they cover, including the part after midnight', () => {
    const windows = [
      { start: '22:00', end: '2:00', weekdays: [0] },
      { start: '9:00', end: '9:00', weekdays: [2], task_type: 'rogue' }
    ]
    expect(longTaskDaySegments(windows, 0, 'sf')).toEqual([
      { start: 1320, end: 1440, kind: 'sf', row: 0 }
    ])
    expect(longTaskDaySegments(windows, 1, 'sf')).toEqual([
      { start: 0, end: 120, kind: 'sf', row: 0 }
    ])
    expect(longTaskDaySegments(windows, 2, 'sf')).toEqual([
      { start: 0, end: 1440, kind: 'rogue', row: 1 }
    ])
    expect(longTaskDaySegments(windows, 3, 'sf')).toEqual([])
  })
})

describe('task requirements', () => {
  it('points enabled MAA tasks to the MAA settings when no directory is set', () => {
    const config = {
      maa_credit_fight: true,
      maa_path: '',
      stage_plan_enable: true,
      stage_plan_runner: 'mower'
    }
    expect(taskUsesMaa(config, 'credit-fight')).toBe(true)
    expect(taskUsesMaa(config, 'stage-plan')).toBe(false)
    expect(taskIssues(config, 'credit-fight', direct)).toEqual([
      {
        text: '需要先设置 MAA 目录',
        fix: 'maa-path',
        action: { label: '更多 MAA 设置', to: '/settings/maa#maa-connection' }
      }
    ])
    expect(taskIssues(config, 'stage-plan', direct)).toEqual([])
    expect(taskIssues({ ...config, maa_path: 'D:/MAA' }, 'credit-fight', direct)).toEqual([])
    // 多开管理器负责 MAA 路径，本实例不提示。
    const managed = configurationContext({ manager_owned_device: true, runtime_platform: 'win32' })
    expect(taskIssues(config, 'credit-fight', managed)).toEqual([])
  })

  it('reports long tasks of MAA types chosen for individual time windows', () => {
    const config = {
      maa_long_task_type: 'sf',
      maa_long_task_weekly_windows: [
        { start: '1:00', end: '2:00', weekdays: [0], task_type: 'rogue' }
      ]
    }
    expect(taskUsesMaa(config, 'long')).toBe(true)
    expect(taskUsesMaa({ ...config, maa_long_task_weekly_windows: [] }, 'long')).toBe(false)
  })

  it('requires MAA only if an active long-task window resolves to an MAA task', () => {
    const nativeWindow = { start: '8:00', end: '12:00', weekdays: [0], task_type: 'ra' }
    const config = {
      maa_rg_enable: 1,
      maa_long_task_type: 'rogue',
      maa_long_task_weekly_windows: [nativeWindow, { start: '1:00', end: '2:00', weekdays: [] }]
    }
    expect(taskTiming(config, 'long').runner).toBe('Mower')
    expect(taskIssues(config, 'long', direct)).toEqual([])
    expect(taskStatus(config, 'long', direct).tone).toBe('on')

    const defaultWindow = { start: '12:00', end: '13:00', weekdays: [0] }
    expect(
      taskIssues(
        { ...config, maa_long_task_weekly_windows: [nativeWindow, defaultWindow] },
        'long',
        direct
      )
    ).toEqual([expect.objectContaining({ text: '需要先设置 MAA 目录' })])
    expect(taskIssues({ ...config, maa_long_task_weekly_windows: [] }, 'long', direct)).toEqual([
      { text: '未选执行时段，暂不会自动执行' }
    ])
  })

  it('requires credentials on the first Skland account for inventory reading', () => {
    const config = reactive({
      maa_depot_enable: true,
      skland_info: [
        { account: 'first', password: ' ' },
        { account: 'second', password: 'example' }
      ]
    })
    expect(taskStatus(config, 'depot', direct).tone).toBe('attention')
    expect(taskIssues(config, 'depot', direct)).toEqual([
      { id: 'skland-account', text: '请填写第一个森空岛账号的手机号和密码' }
    ])
    config.skland_info.reverse()
    expect(taskStatus(config, 'depot', direct).tone).toBe('on')
    config.maa_depot_enable = false
    config.skland_info = []
    expect(taskIssues(config, 'depot', direct)).toEqual([])
  })

  it('requires credentials on selected Skland sign-in accounts and at least one selected server', () => {
    const blank = { account: '', password: '', arknights_isCheck: true, sign_in_official: true }
    const account = {
      account: 'a',
      password: 'example',
      arknights_isCheck: false,
      sign_in_official: true
    }
    const config = { skland_enable: true, skland_info: [blank] }
    const problemIds = () => taskIssues(config, 'skland', direct).map(({ id }) => id)
    expect(problemIds()).toEqual(['skland-account'])
    config.skland_info = [account]
    expect(problemIds()).toEqual(['skland-servers'])
    account.arknights_isCheck = true
    expect(problemIds()).toEqual([])
    config.skland_info.push(blank)
    expect(problemIds()).toEqual(['skland-account'])
    blank.sign_in_official = false
    expect(problemIds()).toEqual([])
    expect(taskSummary(config, 'skland')).toBe('1/2 个账号签到')
    config.skland_enable = false
    config.skland_info = []
    expect(problemIds()).toEqual([])
  })

  it('warns that long tasks without time windows do not start', () => {
    const config = {
      maa_rg_enable: 1,
      maa_long_task_type: 'sf',
      maa_long_task_weekly_windows: [{ start: '1:00', end: '2:00', weekdays: [] }]
    }
    expect(taskIssues(config, 'long', direct)).toEqual([{ text: '未选执行时段，暂不会自动执行' }])
  })

  it('asks a directly launched desktop instance to select a device first', () => {
    expect(readinessIssues({}, direct)).toEqual([
      expect.objectContaining({
        id: 'device',
        action: { label: '连接设备', to: '/settings/device#target' }
      })
    ])
    expect(readinessIssues({ device_profile: { preset_id: 'windows.mumu12' } }, direct)).toEqual([])
    expect(
      readinessIssues(
        {},
        configurationContext({ manager_owned_device: true, runtime_platform: 'win32' })
      )
    ).toEqual([])
    expect(readinessIssues({}, configurationContext({ runtime_platform: 'android' }))).toEqual([])
    expect(readinessIssues({}, configurationContext({ runtime_platform: '' }))).toEqual([])
  })
})

describe('task status', () => {
  it('states whether each task is enabled, needs attention or runs without a switch', () => {
    const config = { recruit_enable: true, trust_rotation_enable: false, stage_plan_enable: true }
    expect(taskStatus(config, 'recruit')).toEqual({ label: '已启用', tone: 'on' })
    expect(taskStatus(config, 'trust')).toEqual({ label: '未启用', tone: 'off' })
    // 由 MAA 刷理智却没有 MAA 目录：已启用，但需要处理。
    expect(taskStatus(config, 'stage-plan')).toEqual({ label: '需要处理', tone: 'attention' })
    expect(taskStatus({ ...config, maa_path: 'D:/MAA' }, 'stage-plan').tone).toBe('on')
    expect(taskStatus(config, 'runorder')).toEqual({ label: '随排班', tone: 'fixed' })
    expect(taskStatus(config, 'workshop')).toEqual({ label: '未配置', tone: 'fixed' })
    expect(taskStatus(config, 'unknown')).toBeNull()
  })
})
