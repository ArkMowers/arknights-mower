import { describe, expect, it } from 'vitest'
import { pinyin_match } from './common.js'

import {
  apply_operator_replace,
  collect_plan_operators,
  swapPlanFacilities,
  swapSubstrings,
  swapTask,
  updateTrigger
} from './plan_edit.js'
import { replace_trigger_operators } from './plan_edit.js'

it('updates operator and facility references in nested function arguments', () => {
  const trigger = {
    function: 'max',
    args: [
      "op_data.operators['能天使'].current_mood()",
      {
        function: 'sum',
        args: [
          "op_data.facility_operator_count('room_1_1')",
          { left: "op_data.operators['能天使'].current_room", operator: '==', right: "'room_1_2'" }
        ]
      }
    ]
  }
  replace_trigger_operators(trigger, '能天使', '德克萨斯')
  updateTrigger(trigger, 'room_1_1', 'room_1_2')
  expect(trigger).toEqual({
    function: 'max',
    args: [
      "op_data.operators['德克萨斯'].current_mood()",
      {
        function: 'sum',
        args: [
          "op_data.facility_operator_count('room_1_2')",
          {
            left: "op_data.operators['德克萨斯'].current_room",
            operator: '==',
            right: "'room_1_1'"
          }
        ]
      }
    ]
  })
})

const empty_conf = {
  rest_in_full: [],
  exhaust_require: [],
  workaholic: [],
  resting_priority: [],
  resting_standby: [],
  refresh_trading: [],
  refresh_drained: [],
  free_blacklist: [],
  ope_resting_priority: []
}

function make_state() {
  return {
    main_plan: {
      room_1_1: {
        name: '贸易站',
        plans: [
          { agent: '能天使', group: '', replacement: ['德克萨斯'] },
          { agent: '德克萨斯', group: '', replacement: [] }
        ]
      }
    },
    main_conf: {
      ...empty_conf,
      rest_in_full: ['能天使', '德克萨斯'],
      workaholic: ['能天使'],
      free_blacklist: ['德克萨斯']
    },
    backup_plans: [
      {
        name: 'plan1',
        plan: {
          room_1_1: {
            name: '制造站',
            plans: [{ agent: '能天使', group: '', replacement: [] }]
          }
        },
        conf: { ...empty_conf, rest_in_full: ['能天使'] },
        trigger: {
          left: "op_data.operators['能天使'].is_working()",
          operator: 'and',
          right: { left: '', operator: '', right: "op_data.operators['德克萨斯'].current_mood()" }
        },
        task: { room_1_1: ['能天使', '德克萨斯'], train: [] }
      }
    ]
  }
}

describe('apply_operator_replace 覆盖范围', () => {
  it('替换主副表的个人上下限并更新已使用干员', () => {
    const state = make_state()
    state.main_conf.operator_mood_limits = { 令: { lower: 0, upper: 12 } }
    state.backup_plans[0].conf.operator_mood_limits = { 令: { lower: 2, upper: 16 } }
    expect(collect_plan_operators(state)).toContain('令')
    apply_operator_replace(state, '令', '夕')
    expect(state.main_conf.operator_mood_limits).toEqual({ 夕: { lower: 0, upper: 12 } })
    expect(state.backup_plans[0].conf.operator_mood_limits).toEqual({ 夕: { lower: 2, upper: 16 } })
    expect(collect_plan_operators(state)).not.toContain('令')
  })
  it.each(['resting_standby', 'resting_priority_replacement', 'free_room_exclusions'])(
    '替换主副表的 %s 名单，并纳入已使用干员集合',
    (field) => {
      const state = make_state()
      state.main_conf[field] = ['乌尔比安']
      state.backup_plans[0].conf[field] = ['乌尔比安']
      expect(collect_plan_operators(state)).toContain('乌尔比安')
      apply_operator_replace(state, '乌尔比安', '斯卡蒂')
      expect(state.main_conf[field]).toEqual(['斯卡蒂'])
      expect(state.backup_plans[0].conf[field]).toEqual(['斯卡蒂'])
      expect(collect_plan_operators(state)).not.toContain('乌尔比安')
    }
  )
  it('替换主表 agent + replacement', () => {
    const state = make_state()
    apply_operator_replace(state, '能天使', '风笛')
    expect(state.main_plan.room_1_1.plans[0].agent).toBe('风笛')
    expect(state.main_plan.room_1_1.plans[0].replacement).toEqual(['德克萨斯'])
    expect(state.main_plan.room_1_1.plans[1].agent).toBe('德克萨斯')
  })

  it('替换主表 conf 8 处', () => {
    const state = make_state()
    apply_operator_replace(state, '能天使', '风笛')
    expect(state.main_conf.rest_in_full).toEqual(['风笛', '德克萨斯'])
    expect(state.main_conf.workaholic).toEqual(['风笛'])
    expect(state.main_conf.free_blacklist).toEqual(['德克萨斯'])
    expect(state.main_conf.exhaust_require).toEqual([])
  })

  it('替换副表 plan + conf', () => {
    const state = make_state()
    apply_operator_replace(state, '能天使', '风笛')
    const backup = state.backup_plans[0]
    expect(backup.plan.room_1_1.plans[0].agent).toBe('风笛')
    expect(backup.conf.rest_in_full).toEqual(['风笛'])
  })

  it('替换副表 trigger（含嵌套表达式）', () => {
    const state = make_state()
    apply_operator_replace(state, '能天使', '风笛')
    const trigger = state.backup_plans[0].trigger
    expect(trigger.left).toBe("op_data.operators['风笛'].is_working()")
    expect(trigger.right.right).toBe("op_data.operators['德克萨斯'].current_mood()")
  })

  it('替换副表 task 数组', () => {
    const state = make_state()
    apply_operator_replace(state, '能天使', '风笛')
    expect(state.backup_plans[0].task.room_1_1).toEqual(['风笛', '德克萨斯'])
  })

  it('单向替换：target 若出现在表达式里保持不变', () => {
    const state = make_state()
    state.backup_plans[0].trigger.left = "op_data.operators['风笛'].is_resting()"
    apply_operator_replace(state, '能天使', '风笛')
    expect(state.backup_plans[0].trigger.left).toBe("op_data.operators['风笛'].is_resting()")
  })

  it('子串碰撞：source 是更长干员名前缀时不误伤', () => {
    // 阿 ⊂ 阿米娅；按引号边界替换 ['阿'] 不得命中 ['阿米娅']
    const state = make_state()
    state.backup_plans[0].trigger.left = "op_data.operators['阿米娅'].is_resting()"
    apply_operator_replace(state, '阿', '风笛')
    expect(state.backup_plans[0].trigger.left).toBe("op_data.operators['阿米娅'].is_resting()")
    expect(state.backup_plans[0].trigger.left).not.toContain('风笛米娅')
  })

  it('backup 缺 conf/task 不崩', () => {
    const state = make_state()
    state.backup_plans[0].conf = undefined
    state.backup_plans[0].task = undefined
    expect(() => apply_operator_replace(state, '能天使', '风笛')).not.toThrow()
  })
})

describe('collect_plan_operators', () => {
  it('收集主表+副表的 agent/replacement/conf/task 干员并去重', () => {
    const ops = collect_plan_operators(make_state())
    expect(ops).toEqual(expect.arrayContaining(['能天使', '德克萨斯']))
    expect(new Set(ops).size).toBe(ops.length)
    expect(ops).not.toContain('风笛')
  })

  it('source 下拉只含排班里出现过的干员', () => {
    const ops = collect_plan_operators(make_state())
    expect(ops).toEqual(['能天使', '德克萨斯'])
  })

  it.each(['main', 'backup'])('收集并筛选只在 %s 多绑组替班列出现的干员', (table) => {
    const state = make_state()
    const plan = table === 'main' ? state.main_plan : state.backup_plans[0].plan
    plan.room_1_1.plans[0].group_bindings = [
      { group: '附加组', replacement: ['夕'] },
      { group: '第二组', replacement: ['令'] }
    ]
    const before = structuredClone(state)
    const ops = collect_plan_operators(state)
    expect(ops).toEqual(expect.arrayContaining(['夕', '令']))
    expect(ops.filter((name) => pinyin_match(name, 'xi'))).toContain('夕')
    expect(ops.includes('令')).toBe(true)
    expect(state).toEqual(before)
  })

  it('多列和主副表共享的替班干员只出现一次', () => {
    const state = make_state()
    state.main_plan.room_1_1.plans[0].group_bindings = [
      { group: '第一组', replacement: ['德克萨斯', '夕'] },
      { group: '第二组', replacement: ['夕', '令'] }
    ]
    state.backup_plans[0].plan.room_1_1.plans[0].group_bindings = [
      { group: '副表组', replacement: ['夕', '令'] }
    ]
    const ops = collect_plan_operators(state)
    expect(ops).toEqual(['能天使', '德克萨斯', '夕', '令'])
  })

  it.each(['main', 'backup'])('选中 %s 附加列的干员后替换全部对应绑定', (table) => {
    const state = make_state()
    const plan = table === 'main' ? state.main_plan : state.backup_plans[0].plan
    const slot = plan.room_1_1.plans[0]
    slot.group_bindings = [
      { group: '夕组', replacement: ['夕', '令'] },
      { group: '第二组', replacement: ['夕'] }
    ]
    expect(collect_plan_operators(state)).toContain('夕')
    apply_operator_replace(state, '夕', '风笛')
    expect(slot.group_bindings).toEqual([
      { group: '夕组', replacement: ['风笛', '令'] },
      { group: '第二组', replacement: ['风笛'] }
    ])
    expect(slot.agent).toBe('能天使')
    expect(slot.replacement).toEqual(table === 'main' ? ['德克萨斯'] : [])
    const ops = collect_plan_operators(state)
    expect(ops).toContain('风笛')
    expect(ops).not.toContain('夕')
  })
})

describe('排班高级设置和副表分组中的干员', () => {
  it('收集仅出现在监视或宿舍隔离中的干员，替换时保留分组和同名绑组设置', () => {
    const state = make_state()
    state.advanced_settings = {
      favorite: ['阿', '阿米娅', '能天使'],
      dorm_isolation: [['初雪', '阿'], ['夕', '阿'], []],
      group_resting_thresholds: { 阿: 0.5 },
      group_mood_gap_exclusions: ['阿']
    }
    const before = structuredClone(state)
    const names = collect_plan_operators(state)
    expect(names).toEqual(expect.arrayContaining(['阿', '阿米娅', '初雪', '夕']))
    expect(names.filter((name) => name === '阿')).toHaveLength(1)
    expect(state).toEqual(before)

    apply_operator_replace(state, '阿', '令')
    expect(state.advanced_settings).toEqual({
      favorite: ['令', '阿米娅', '能天使'],
      dorm_isolation: [['初雪', '令'], ['夕', '令'], []],
      group_resting_thresholds: { 阿: 0.5 },
      group_mood_gap_exclusions: ['阿']
    })
    expect(collect_plan_operators(state)).not.toContain('阿')
    expect(collect_plan_operators(state)).toContain('令')
  })

  it('目标已在名单时只在各自名单内去重，副表任务位置不合并', () => {
    const state = make_state()
    state.advanced_settings = {
      favorite: ['能天使', '夕', '令'],
      dorm_isolation: [['令', '夕', '能天使'], ['能天使', '令'], ['令']]
    }
    state.backup_plans[0].task.central = ['能天使', 'Current', '令', 'Free']
    apply_operator_replace(state, '能天使', '令')
    expect(state.advanced_settings.favorite).toEqual(['令', '夕'])
    expect(state.advanced_settings.dorm_isolation).toEqual([['令', '夕'], ['令'], ['令']])
    expect(state.backup_plans[0].task.central).toEqual(['令', 'Current', '令', 'Free'])
  })

  it('同步副表与分组的嵌套条件，忽略组名、材料名和字符串中的相似文本', () => {
    const state = make_state()
    state.backup_plans[0].trigger.left = 'op_data.operators["初雪"].is_working()'
    state.backup_groups = [
      {
        id: 'g',
        name: '令',
        trigger: {
          function: 'max',
          args: [
            "op_data.operators['令'].current_mood()",
            { left: 'op_data.operators["令"].current_room', operator: '==', right: "'central'" },
            "op_data . operators [ '令' ].is_working()",
            "op_data.group_min_mood('令')",
            "op_data.inventory_count('夕')",
            'op_data.group_max_mood("op_data.operators[\'令\']")',
            "op_data.operators['令'].mood + op_data.operators['初雪'].mood"
          ]
        }
      }
    ]
    const before = structuredClone(state)
    expect(collect_plan_operators(state)).toEqual(expect.arrayContaining(['令', '初雪']))
    expect(collect_plan_operators(state)).not.toContain('夕')
    expect(state).toEqual(before)
    apply_operator_replace(state, '令', '风笛')
    apply_operator_replace(state, '初雪', '风笛')
    expect(state.backup_groups[0].name).toBe('令')
    expect(state.backup_groups[0].trigger.args).toEqual([
      "op_data.operators['风笛'].current_mood()",
      { left: 'op_data.operators["风笛"].current_room', operator: '==', right: "'central'" },
      "op_data . operators [ '风笛' ].is_working()",
      "op_data.group_min_mood('令')",
      "op_data.inventory_count('夕')",
      'op_data.group_max_mood("op_data.operators[\'令\']")',
      "op_data.operators['风笛'].mood + op_data.operators['风笛'].mood"
    ])
    expect(state.backup_plans[0].trigger.left).toBe('op_data.operators["风笛"].is_working()')
    expect(collect_plan_operators(state)).not.toContain('令')
  })
})

describe('复用自 PlanEditor 的换位工具', () => {
  it('swapSubstrings 双向交换', () => {
    expect(swapSubstrings('a-b-a-c', 'a', 'b')).toBe('b-a-b-c')
  })

  it('swapTask 交换对象键', () => {
    const tasks = { a: 1, b: 2 }
    swapTask(tasks, 'a', 'b')
    expect(tasks).toEqual({ a: 2, b: 1 })
  })

  it('updateTrigger 递归替换嵌套表达式', () => {
    const trigger = {
      left: '能天使',
      operator: 'and',
      right: { left: '', operator: '', right: '能天使' }
    }
    updateTrigger(trigger, '能天使', '德克萨斯')
    expect(trigger.left).toBe('德克萨斯')
    expect(trigger.right.right).toBe('德克萨斯')
  })

  it('交换设施时同步交换当前副表及其他副表的条件位置', () => {
    const main = { room_1_1: { name: 'A' }, room_1_2: { name: 'B' } }
    const backups = [
      {
        plan: { room_1_1: { name: 'A0' }, room_1_2: { name: 'B0' } },
        task: { room_1_1: ['甲'] },
        trigger: {
          left: "op_data.facility_product('room_1_1')",
          operator: '==',
          right: 'gold'
        }
      },
      {
        plan: { room_1_1: { name: 'A1' }, room_1_2: { name: 'B1' } },
        task: { room_1_2: ['乙'] },
        trigger: {
          left: "op_data.facility_product('room_1_2')",
          operator: '==',
          right: 'exp3'
        }
      }
    ]

    swapPlanFacilities(main, backups, 0, 'room_1_1', 'room_1_2')

    expect(main.room_1_1.name).toBe('B')
    expect(backups[0].plan.room_1_1.name).toBe('B0')
    expect(backups[0].task).toEqual({ room_1_2: ['甲'] })
    expect(backups[0].trigger.left).toContain("'room_1_2'")
    expect(backups[1].plan.room_1_1.name).toBe('B1')
    expect(backups[1].task).toEqual({ room_1_1: ['乙'] })
    expect(backups[1].trigger.left).toContain("'room_1_1'")
  })
})

it.each(['main', 0, '0'])(
  '设施换位同步全部显式无人机目标，保留继承和任意贸易站，当前表 %s',
  (active) => {
    const main = { room_1_1: { name: 'A' }, room_1_2: { name: 'B' } }
    const mainSettings = { drone_room: 'room_1_2', drone_count_limit: 130, drone_interval: 2.5 }
    const rooms = ['room_1_1', 'room_1_2', 'room_3_3', '', null, undefined]
    const backups = rooms.map((room) => ({
      plan: structuredClone(main),
      conf: room === undefined ? {} : { drone_room: room, drone_count_limit: 150 },
      task: {},
      trigger: {}
    }))
    swapPlanFacilities(main, backups, active, 'room_1_1', 'room_1_2', mainSettings)
    expect(mainSettings).toEqual({
      drone_room: 'room_1_1',
      drone_count_limit: 130,
      drone_interval: 2.5
    })
    expect(backups.map((backup) => backup.conf.drone_room)).toEqual([
      'room_1_2',
      'room_1_1',
      'room_3_3',
      '',
      null,
      undefined
    ])
    expect(backups.at(-1).conf).not.toHaveProperty('drone_room')
    expect(backups.slice(0, -1).every((backup) => backup.conf.drone_count_limit === 150)).toBe(true)
  }
)
