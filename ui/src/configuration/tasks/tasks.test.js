import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp, h, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createPinia } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { usePlanStore } from '@/stores/plan'
import WeeklyPlanSelector from '@/components/WeeklyPlanSelector.vue'
import ClueTask from './ClueTask.vue'
import CreditFightTask from './CreditFightTask.vue'
import CreditShopTask from './CreditShopTask.vue'
import DepotTask from './DepotTask.vue'
import EventShopTask from './EventShopTask.vue'
import EventSignInTask from './EventSignInTask.vue'
import MailTask from './MailTask.vue'
import RecruitTask from './RecruitTask.vue'
import RewardsTask from './RewardsTask.vue'
import RunOrderTask from './RunOrderTask.vue'
import SklandTask from './SklandTask.vue'
import TrustTask from './TrustTask.vue'
import { maaRewardFields } from '../taskState'

const state = vi.hoisted(() => ({ messages: [] }))

vi.mock('@/components/SessionLink.vue', () => ({
  default: {
    props: ['to'],
    setup:
      (props, { slots }) =>
      () =>
        h('a', { href: props.to }, slots.default?.())
  }
}))

// 森空岛账号列表是设置中的同一组件，这里只确认它出现在哪个任务里、是否带设置页的定位点。
vi.mock('@/components/SKLand.vue', () => ({
  default: {
    props: ['anchor'],
    setup: (props) => () => h('section', { 'data-skland-accounts': props.anchor || 'none' })
  }
}))

vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() })
}))
vi.mock('naive-ui', async (original) => {
  const library = await original()
  const wrapper = (name) => ({
    inheritAttrs: false,
    props: ['value', 'checked', 'disabled', 'loading', 'type'],
    setup(props, { attrs, slots }) {
      return () =>
        h(
          name === 'NButton' ? 'button' : 'div',
          {
            'data-control': name,
            'aria-label': attrs['aria-label'],
            'data-checked':
              name === 'NSwitch' || name === 'NCheckbox'
                ? String(Boolean(props.value ?? props.checked))
                : undefined,
            disabled: props.disabled || undefined
          },
          [slots.default?.(), slots.icon?.()]
        )
    }
  })
  return {
    ...library,
    ...Object.fromEntries(
      Object.keys(library)
        .filter((name) => /^N[A-Z]/.test(name))
        .map((name) => [name, wrapper(name)])
    ),
    useMessage: () => ({ error: (text) => state.messages.push(text) })
  }
})

const axios = { get: vi.fn() }
let store

beforeEach(() => {
  state.messages = []
  axios.get.mockReset()
})

afterEach(() => {
  store?.$dispose()
})

function createApp(component, overrides = {}) {
  let bindings
  const Subject = {
    ...component,
    setup(props, context) {
      bindings = component.setup(props, context)
      return bindings
    }
  }
  const app = createSSRApp({ render: () => h(Subject) })
  app.use(createPinia())
  app.provide('axios', axios)
  app.provide('loaded', ref(false))
  app.provide('mobile', ref(false))
  store = app.runWithContext(() => useConfigStore())
  Object.assign(store, overrides)
  return { app, bindings: () => bindings }
}

async function render(component, overrides = {}) {
  const { app } = createApp(component, overrides)
  return renderToString(app)
}

const switchState = (html, label) =>
  html.match(new RegExp(`data-control="NSwitch" aria-label="${label}" data-checked="(\\w+)"`))?.[1]

const account = (overrides = {}) => ({
  account: 'example-account',
  password: 'example-password',
  arknights_isCheck: true,
  sign_in_official: true,
  sign_in_bilibili: true,
  endfield_isCheck: false,
  sign_in_endfield_official: false,
  sign_in_endfield_bilibili: false,
  cultivate_select: true,
  ...overrides
})

describe('task editors share one compact field language', () => {
  it('labels each control briefly and uses switches for on/off settings', async () => {
    const html = await render(ClueTask, { leifeng_mode: true, clue_message_board_enable: false })
    expect(html).toContain('class="task-field task-field--inline"')
    expect(html).toContain('赠送多余的线索')
    expect(switchState(html, '雷锋模式')).toBe('true')
    expect(switchState(html, '领取信息板信用')).toBe('false')
    expect(html).not.toContain('data-control="NCheckbox"')
  })

  it('keeps the run rules of tasks without parameters behind one help button', async () => {
    const html = await render(EventSignInTask)
    expect(html).toContain('无需设置。')
    expect(html).toContain('十五日签到')
    expect(html).toContain('class="task-rules-list"')
    expect(html).not.toContain('data-control="NSwitch"')
  })
})

describe('run order editor', () => {
  it('states the entry time and hides Grandet details while drones complete orders', async () => {
    const grandet = { enable: true, buffer_time: 25, back_to_index: true }
    let html = await render(RunOrderTask, { run_order_delay: 8, run_order_grandet_mode: grandet })
    expect(html).toContain('订单完成前 8 分钟进站')
    expect(html).toContain('葛朗台缓冲时间')
    expect(switchState(html, '跑单网络自适应')).toBe('false')

    html = await render(RunOrderTask, {
      run_order_grandet_mode: { enable: false, buffer_time: 25, back_to_index: true }
    })
    expect(html).toContain('用无人机立即完成订单')
    expect(html).not.toContain('>葛朗台缓冲时间<')
    expect(store.run_order_grandet_mode).toEqual({
      enable: false,
      buffer_time: 25,
      back_to_index: true
    })
  })

  it('turns Grandet mode on and off in place', async () => {
    const grandet = { enable: false, buffer_time: 25 }
    const { app, bindings } = createApp(RunOrderTask, { run_order_grandet_mode: grandet })
    await renderToString(app)
    bindings().grandet.value = true
    expect(store.run_order_grandet_mode).toEqual({ enable: true, buffer_time: 25 })
  })
})

describe('Skland sign-in editor', () => {
  it('shows the account list above the games and servers of each account', async () => {
    const html = await render(SklandTask, { skland_info: [account()] })
    // 账号列表直接显示在任务里，不带设置页的定位点，也不再链接到设置。
    expect(html).toContain('data-skland-accounts="none"')
    expect(html.indexOf('data-skland-accounts')).toBeLessThan(html.indexOf('签到的游戏和区服'))
    expect(html).not.toContain('/settings/accounts')
    expect(html).toContain('example-account')
    expect(html).toContain('data-tip="签到：明日方舟 官服、B服"')
    expect(html).toContain('终末地')
    expect(html).toContain('测试签到')
    expect(html).toContain('tmp/skland.csv')
    expect(axios.get).not.toHaveBeenCalled()
  })

  it('shows only the account list until an account is added', async () => {
    const html = await render(SklandTask, { skland_info: [] })
    expect(html).toContain('data-skland-accounts="none"')
    expect(html).not.toContain('签到的游戏和区服')
    expect(html).not.toContain('测试签到')
  })

  it('keeps the game flag in step with its servers', async () => {
    const { app, bindings } = createApp(SklandTask, { skland_info: [account()] })
    await renderToString(app)
    const [arknights, endfield] = bindings().games
    const item = store.skland_info[0]
    bindings().setServer(item, arknights, 'sign_in_official', false)
    expect(item.arknights_isCheck).toBe(true)
    bindings().setServer(item, arknights, 'sign_in_bilibili', false)
    expect(item.arknights_isCheck).toBe(false)
    bindings().setServer(item, endfield, 'sign_in_endfield_bilibili', true)
    expect(item.endfield_isCheck).toBe(true)
    expect(bindings().accountSummary(item)).toBe('签到：终末地 B服')
  })

  it('leaves other servers off when enabling one server under a disabled legacy game', async () => {
    const { app, bindings } = createApp(SklandTask, {
      skland_info: [account({ arknights_isCheck: false })]
    })
    const html = await renderToString(app)
    const [arknights] = bindings().games
    const item = store.skland_info[0]
    const shownSelections = [...html.matchAll(/data-control="NCheckbox" data-checked="(\w+)"/g)]
    expect(shownSelections.map((match) => match[1])).toEqual(['false', 'false', 'false', 'false'])
    expect(html).toContain('data-tip="未选择区服，不会签到"')
    expect(html).toContain('aria-description="未选择区服，不会签到"')
    expect(item.sign_in_official).toBe(true)

    bindings().setServer(item, arknights, 'sign_in_bilibili', true)

    expect(item.arknights_isCheck).toBe(true)
    expect(item.sign_in_official).toBe(false)
    expect(item.sign_in_bilibili).toBe(true)
    expect(bindings().accountSummary(item)).toBe('签到：明日方舟 B服')
  })

  it('allows one sign-in test at a time and shows the result or a short failure', async () => {
    const { app, bindings } = createApp(SklandTask, { skland_info: [account()] })
    await renderToString(app)
    let finish
    axios.get.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    const signing = bindings().testSign()
    await bindings().testSign()
    expect(bindings().message.value).toBe('正在测试签到……')
    expect(axios.get).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('/check-skland-sign'))
    finish({ data: ['官服签到成功', 'B服今天已签到'] })
    await signing
    expect(bindings().message.value).toBe('官服签到成功\nB服今天已签到')
    expect(bindings().failed.value).toBe(false)

    axios.get.mockRejectedValueOnce(new Error('连接中断'))
    await bindings().testSign()
    expect(bindings().failed.value).toBe(true)
    expect(bindings().message.value).toBe('测试签到失败，请检查连接后重试')
  })

  it('does not test accounts without credentials', async () => {
    const { app, bindings } = createApp(SklandTask, { skland_info: [account({ password: '' })] })
    await renderToString(app)
    await bindings().testSign()
    expect(axios.get).not.toHaveBeenCalled()
  })
})

describe('weekly plan creation', () => {
  it('keeps the modal open for a duplicate name including the active plan', async () => {
    const { app, bindings } = createApp(WeeklyPlanSelector, {
      maa_weekly_plan_active: '当前方案',
      maa_weekly_plan_options: ['活动方案']
    })
    const save = vi.spyOn(store, 'update_weekly_plan_active')
    await renderToString(app)
    bindings().openDialog('create')

    for (const name of [' 活动方案 ', '当前方案']) {
      bindings().newPlanName.value = name
      await bindings().createPlan()
      expect(bindings().duplicatePlanName.value).toBe(true)
      expect(bindings().dialog.value).toBe('create')
      expect(bindings().newPlanName.value).toBe(name)
    }
    expect(store.maa_weekly_plan_active).toBe('当前方案')
    expect(save).not.toHaveBeenCalled()
  })

  it('preserves the name after a failed save and closes after a successful retry', async () => {
    const { app, bindings } = createApp(WeeklyPlanSelector, {
      maa_weekly_plan_active: '当前方案',
      maa_weekly_plan_options: ['当前方案']
    })
    const save = vi
      .spyOn(store, 'update_weekly_plan_active')
      .mockRejectedValueOnce(new Error('连接中断'))
      .mockResolvedValueOnce({})
    await renderToString(app)
    bindings().openDialog('create')
    bindings().newPlanName.value = ' 新方案 '

    await bindings().createPlan()
    expect(bindings().dialog.value).toBe('create')
    expect(bindings().newPlanName.value).toBe(' 新方案 ')
    expect(bindings().error.value).toBe('连接中断')

    await bindings().createPlan()
    expect(save).toHaveBeenCalledTimes(2)
    expect(save).toHaveBeenLastCalledWith('新方案', store.maa_weekly_plan, { createOnly: true })
    expect(bindings().dialog.value).toBe('')
    expect(bindings().newPlanName.value).toBe('')
    expect(bindings().error.value).toBe('')
  })
})

describe('daily task editors', () => {
  it('keeps the mail cleanup choice separate from MAA mail rewards', async () => {
    const html = await render(MailTask, { mail_skip_clear_read: true, check_mail_enable: false })
    expect(switchState(html, '跳过清除已读')).toBe('true')
    expect(html).toContain('领取所有邮件奖励')
    expect(store.maa_mail).toBe(false)
  })

  it('selects each MAA reward with its own switch', async () => {
    const html = await render(
      RewardsTask,
      Object.fromEntries(maaRewardFields.map((key) => [key, key === 'maa_orundum']))
    )
    const labels = [...html.matchAll(/data-control="NSwitch" aria-label="([^"]+)"/g)].map(
      (match) => match[1]
    )
    expect(labels).toEqual([
      '领取所有邮件奖励',
      '进行每日免费单抽',
      '领取幸运墙合成玉',
      '领取限时开采许可合成玉',
      '领取赠送月卡奖励',
      '领取限时签到活动奖励'
    ])
    expect(switchState(html, '领取幸运墙合成玉')).toBe('true')
    expect(switchState(html, '领取赠送月卡奖励')).toBe('false')
  })

  it('separates the six ticket purchases by store and floor', async () => {
    const html = await render(RewardsTask, { maa_yellow_ticket_module_data_block: true })
    expect(html).toContain('兑换会消耗对应的凭证')
    expect(html).toContain('当月买空第一层后解锁')
    expect(
      [...html.matchAll(/data-control="NCheckbox" aria-label="([^"]+)" data-checked="(\w+)"/g)].map(
        (match) => match.slice(1)
      )
    ).toEqual([
      ['绿票 · 第一层兑换全部商品', 'false'],
      ['绿票 · 第二层兑换寻访凭证', 'false'],
      ['绿票 · 第二层兑换招聘许可', 'false'],
      ['黄票兑换寻访凭证', 'false'],
      ['黄票兑换模组数据块', 'true'],
      ['红票兑换模组数据块', 'false']
    ])
  })

  it('stores the credit fight squad as a number', async () => {
    const { app, bindings } = createApp(CreditFightTask, { credit_fight: { squad: 2 } })
    const html = await renderToString(app)
    expect(html).toContain('使用第二编队中的干员')
    expect(html).not.toContain('class="settings-row"')
    bindings().squad.value = '4'
    expect(store.credit_fight).toEqual({ squad: 4 })
  })
})

describe('periodic task editors', () => {
  it('names the recruitment threshold in its description and shows manual-only options', async () => {
    let html = await render(RecruitTask, { recruitment_permit: 12, recruit_auto_5: 1 })
    expect(html).toContain('招聘许可少于 12 张时跳过三星招募')
    expect(html).not.toContain('组合唯一时自动选择')
    html = await render(RecruitTask, { recruitment_permit: 12, recruit_auto_5: 2 })
    expect(html).toContain('组合唯一时自动选择')
    expect(html).toContain('自动招募未满潜支援机械')
  })

  it('keeps the trust threshold while preferring low trust is off', async () => {
    const html = await render(TrustTask, {
      trust_rotation_prefer_low: false,
      trust_rotation_threshold: 120,
      trust_rotation_interval: 48
    })
    expect(html).toContain('现任信赖达到 200% 后更换')
    expect(html).toContain('检查间隔')
    expect(html).toContain('task-field task-field--disabled')
    expect(store.trust_rotation_threshold).toBe(120)
    expect(store.trust_rotation_interval).toBe(48)
  })

  it('reads the depot from the first account only', async () => {
    const accounts = [account({ cultivate_select: false }), account({ account: 'second' })]
    const { app, bindings } = createApp(DepotTask, { skland_info: accounts, maa_gap: 3 })
    const html = await renderToString(app)
    expect(html).toContain('example-account')
    expect(html).not.toContain('second')
    // 日常任务间隔和账号列表与设置中的是同一项，直接在任务里修改。
    expect(html).toContain('日常任务间隔')
    expect(html).toContain('data-skland-accounts="none"')
    expect(html).not.toContain('/settings/accounts')
    expect(bindings().server.value).toBe('bilibili')
    bindings().server.value = 'official'
    expect(store.skland_info[0].cultivate_select).toBe(true)
    expect(store.skland_info[1].cultivate_select).toBe(true)
  })

  it('rejects a negative credit shop threshold', async () => {
    const { app, bindings } = createApp(CreditShopTask, { credit_shop_value_threshold: 0.045 })
    await renderToString(app)
    bindings().updateThreshold(-1)
    expect(store.credit_shop_value_threshold).toBe(0.045)
    bindings().updateThreshold(0.036)
    expect(store.credit_shop_value_threshold).toBe(0.036)
  })

  it('chooses the credit shop threshold by base layout and keeps a custom choice', async () => {
    const { app, bindings } = createApp(CreditShopTask, { credit_shop_value_threshold: 0.045 })
    const plan = app.runWithContext(() => usePlanStore())
    plan.plan = {
      room_1_1: { name: '发电站', plans: [] },
      room_2_1: { name: '发电站', plans: [] },
      room_3_1: { name: '发电站', plans: [] }
    }
    const html = await renderToString(app)
    expect(html).toContain('排班中有 3 座发电站')
    expect(html).toContain('改用三电')
    expect(bindings().layout.value).toBe('2')

    bindings().selectLayout('3')
    expect(store.credit_shop_value_threshold).toBe(0.036)
    expect(bindings().mismatch.value).toBe(false)
    bindings().applyPreset('3', true)
    expect(store.credit_shop_value_threshold).toBe(0.032)

    bindings().selectLayout('custom')
    expect(bindings().layout.value).toBe('custom')
    expect(store.credit_shop_value_threshold).toBe(0.032)
    bindings().updateThreshold(0.036)
    expect(bindings().layout.value).toBe('custom')

    bindings().selectLayout('2')
    expect(store.credit_shop_value_threshold).toBe(0.045)
    store.credit_shop_value_threshold = 0.05
    expect(bindings().layout.value).toBe('custom')
  })

  it('selects SS reruns together and clears only confirmed endings at the server deadline', async () => {
    vi.useFakeTimers()
    try {
      const { app, bindings } = createApp(EventShopTask, {
        maa_event_shop: { enable: true, blacklist: ['赤金'], rerun_blacklist: ['act1sre'] }
      })
      await renderToString(app)
      const pending = { id: 'act3sre', name: '未复刻', end_ts: null }
      const open = { id: 'act2sre', name: '当前复刻', end_ts: 200 }
      axios.get
        .mockResolvedValueOnce({ data: { now: 199, reruns: [open, pending], ended_reruns: [] } })
        .mockResolvedValueOnce({ data: { now: 200, reruns: [pending], ended_reruns: ['act2sre'] } })
      await bindings().refreshReruns()
      expect(axios.get).toHaveBeenCalledWith(expect.stringMatching(/\/maa-event-shop$/))
      expect(bindings().rerunOptions.value).toEqual([
        { label: '当前复刻', value: 'act2sre' },
        { label: '未复刻', value: 'act3sre' }
      ])
      bindings().selectAllReruns()
      expect(store.maa_event_shop.rerun_blacklist).toEqual(['act1sre', 'act2sre', 'act3sre'])
      await vi.advanceTimersByTimeAsync(1000)
      expect(bindings().rerunOptions.value).toEqual([{ label: '未复刻', value: 'act3sre' }])
      expect(store.maa_event_shop.rerun_blacklist).toEqual(['act1sre', 'act3sre'])
      expect(store.maa_event_shop.blacklist).toEqual(['赤金'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('offers known item names for the event shop blacklist and reports refresh failures', async () => {
    const { app, bindings } = createApp(EventShopTask, {
      shop_list: [{ label: '赤金', value: '赤金' }],
      item_list: [{ label: '数据增补条', value: '数据增补条' }],
      maa_event_shop: { enable: false, switch_source: '活动方案', blacklist: [] }
    })
    axios.get.mockResolvedValue({ data: { reruns: [] } })
    store.load_item = vi.fn(async () => {
      throw { response: { data: { message: '活动商店读取失败' } } }
    })
    const html = await renderToString(app)
    expect(html).toContain('日常任务间隔')
    const options = bindings().blacklistOptions.value
    expect(options.slice(0, 3)).toEqual([
      { label: '信物', value: '当期信物', plain: true },
      { label: '家具', value: '当期家具', plain: true },
      { label: '皮肤', value: '当期皮肤', plain: true }
    ])
    const values = options.map((item) => item.value)
    expect(values).toEqual(
      expect.arrayContaining([
        '往期干员及信物',
        '往期干员信物',
        '头像',
        '名片主题',
        '作战记录',
        '技巧概要',
        '芯片',
        '寻访凭证',
        '模组数据块',
        '芯片助剂',
        '高级作战记录',
        '技巧概要·卷3',
        '狙击芯片',
        '数据增补条',
        '数据增补仪',
        '家具零件',
        '赤金'
      ])
    )
    expect(new Set(values).size).toBe(values.length)
    expect(bindings().keywordOption('家具').label).toBe('关键词「家具」')
    expect(store.maa_event_shop.blacklist).toEqual([])
    await bindings().refresh()
    expect(state.messages).toEqual(['活动商店读取失败'])
    expect(bindings().refreshing.value).toBe(false)
    expect(store.maa_event_shop.switch_source).toBe('活动方案')
  })
})
