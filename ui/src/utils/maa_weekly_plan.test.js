import { describe, expect, it } from 'vitest'

import {
  buildStageOptions,
  buildTableStageOptions,
  createStageOption,
  CHIP_STAGES,
  formatStageStock,
  getGameWeekdayIndex,
  isStageAvailableOnWeekday,
  mergeTableStageOrder,
  normalizeCreatedStage,
  promoteChipStageOrder,
  reorderWeeklyPlanStages,
  setStageForWeekday,
  splitStageInventoryLabel
} from './maa_weekly_plan.js'

describe('刷理智周计划双视图同步', () => {
  it('技能书分卷显示库存，缺失数量与零库存分开显示', () => {
    expect(formatStageStock([{ name: '技巧概要·卷2' }])).toBe('')
    const stock = formatStageStock([
      { name: '技巧概要·卷3', count: 1032 },
      { name: '技巧概要·卷2' },
      { name: '技巧概要·卷1', count: 0 }
    ])
    expect(stock.replace(/\s+/g, ' ')).toBe('库存：卷3 1,032 卷2 — 卷1 0')
  })

  it.each([
    ['CE', 'CE-6', '龙门币'],
    ['LS', 'LS-6', '经验书'],
    ['CA', 'CA-5', '技能书'],
    ['AP', 'AP-5', '红票'],
    ['SK', 'SK-5', '碳本']
  ])('MAA 将 %s 显示为自动选关并保留方案代号', (prefix, value, label) => {
    expect(buildStageOptions([], 'maa')).toContainEqual({ label: `${label} (${prefix})`, value })
    expect(buildStageOptions([], 'mower')).toContainEqual({ label: `${label} (${value})`, value })
    expect(createStageOption(prefix, 'maa')).toEqual({ label, value })
    expect(createStageOption(prefix + '-3', 'maa').value).toBe(prefix + '-3')
  })

  it('凌晨 4 点前仍使用前一天的刷取计划', () => {
    expect(getGameWeekdayIndex(new Date('2026-09-20T19:47:00.000Z'))).toBe(6)
    expect(getGameWeekdayIndex(new Date('2026-09-20T19:59:59.999Z'))).toBe(6)
  })

  it('凌晨 4 点起切换到新的刷取日', () => {
    expect(getGameWeekdayIndex(new Date('2026-09-20T20:00:00.000Z'))).toBe(0)
  })

  it('表格动态包含资源包活动关卡，并保留列表中的自定义关卡', () => {
    const options = buildTableStageOptions(
      [{ value: 'ACT-9', label: 'ACT-9:材料', code: 'ACT-9' }],
      [{ weekday: '周一', stage: ['CUSTOM-1', 'ACT-9'] }]
    )

    expect(options.find((option) => option.value === 'ACT-9')).toMatchObject({
      value: 'ACT-9',
      label: 'ACT-9:材料'
    })
    expect(options[0].value).toBe('Annihilation')
    expect(options[1].value).toBe('ACT-9')
    expect(options.map((option) => option.value)).toContain('CUSTOM-1')
    expect(options.filter((option) => option.value === 'ACT-9')).toHaveLength(1)
  })

  it('列表和表格在当期剿灭后同时显示开放关卡和预载复刻，保留原关卡代号', () => {
    const activity = [
      { value: 'DS-7', label: 'DS-7:凝胶(库存:2)' },
      { value: 'UR-8', label: 'UR-8（预载）:晶体元件(库存:5)' }
    ]
    for (const options of [buildStageOptions(activity), buildTableStageOptions(activity)]) {
      expect(options.slice(0, 3).map((option) => option.value)).toEqual([
        'Annihilation',
        'DS-7',
        'UR-8'
      ])
      expect(options.slice(1, 3)).toEqual(activity)
    }
  })

  it('新活动插入当期剿灭之后，同时保留用户已有拖动顺序', () => {
    const options = buildTableStageOptions([{ value: 'ACT-9', label: 'ACT-9:材料' }])
    const ordered = mergeTableStageOrder(options, ['Annihilation', '1-7', 'CE-6'], ['ACT-9'])
    expect(ordered.slice(0, 4).map((option) => option.value)).toEqual([
      'Annihilation',
      'ACT-9',
      '1-7',
      'CE-6'
    ])

    const userOrdered = mergeTableStageOrder(options, ['1-7', 'Annihilation', 'ACT-9'], ['ACT-9'])
    expect(userOrdered.slice(0, 3).map((option) => option.value)).toEqual([
      '1-7',
      'Annihilation',
      'ACT-9'
    ])
  })

  it('芯片一键排序保留其他关卡相对顺序，剿灭后包含全部八个芯片关卡', () => {
    const current = ['CE-6', 'PR-D-2', '1-7', 'Annihilation', 'ACT-9']
    const order = promoteChipStageOrder(current)
    expect(order).toEqual(['Annihilation', ...CHIP_STAGES, 'CE-6', '1-7', 'ACT-9'])
    expect(CHIP_STAGES).toHaveLength(8)
    expect(promoteChipStageOrder(order)).toEqual(order)
    expect(promoteChipStageOrder([])).toEqual(['Annihilation', ...CHIP_STAGES])
    expect(current).toEqual(['CE-6', 'PR-D-2', '1-7', 'Annihilation', 'ACT-9'])
  })

  it('芯片排序同步每天的执行顺序，保留勾选、未勾选剿灭及每日其他设置', () => {
    const plan = [
      { weekday: '周一', stage: ['1-7', 'PR-A-1', 'Annihilation', 'PR-B-2'], medicine: 2 },
      { weekday: '周二', stage: ['CUSTOM-1', 'PR-D-2', 'CE-6'], sanity_threshold: 50 },
      { weekday: '周三', stage: [] }
    ]
    reorderWeeklyPlanStages(plan, promoteChipStageOrder([]))
    expect(plan).toEqual([
      { weekday: '周一', stage: ['Annihilation', 'PR-A-1', 'PR-B-2', '1-7'], medicine: 2 },
      { weekday: '周二', stage: ['PR-D-2', 'CUSTOM-1', 'CE-6'], sanity_threshold: 50 },
      { weekday: '周三', stage: [] }
    ])
  })

  it('芯片提升后加载新活动不打断顶部芯片关卡', () => {
    const options = buildTableStageOptions([{ value: 'ACT-9', label: 'ACT-9' }])
    const order = promoteChipStageOrder(['1-7'])
    expect(
      mergeTableStageOrder(options, order, ['ACT-9'])
        .slice(0, 11)
        .map((option) => option.value)
    ).toEqual(['Annihilation', ...CHIP_STAGES, 'ACT-9', '1-7'])
  })

  it('点击表格格子直接更新列表计划使用的同一份 stage 数组', () => {
    const plan = [{ weekday: '周一', stage: ['1-7'] }]
    setStageForWeekday(plan, '周一', 'ACT-9', true, ['ACT-9', '1-7'])
    expect(plan[0].stage).toEqual(['ACT-9', '1-7'])

    setStageForWeekday(plan, '周一', 'ACT-9', false, ['ACT-9', '1-7'])
    expect(plan[0].stage).toEqual(['1-7'])
  })

  it('表格沿用资源关开放日，并允许活动与自定义关每天配置', () => {
    expect(isStageAvailableOnWeekday('CE-6', '周一')).toBe(false)
    expect(isStageAvailableOnWeekday('CE-6', '周二')).toBe(true)
    expect(isStageAvailableOnWeekday('ACT-9', '周一')).toBe(true)
  })

  it('兼容旧表格使用的磨难难度输入', () => {
    expect(normalizeCreatedStage('14-21磨难')).toBe('14-21-HARD')
    expect(normalizeCreatedStage('14-21困难')).toBe('14-21-HARD')
  })

  it('用户调整表格顺序后，同步更新每天列表计划的关卡优先级', () => {
    const plan = [
      { weekday: '周一', stage: ['1-7', 'ACT-9'] },
      { weekday: '周二', stage: ['CUSTOM-1', 'ACT-9'] }
    ]

    reorderWeeklyPlanStages(plan, ['ACT-9', '1-7', 'CUSTOM-1'])

    expect(plan[0].stage).toEqual(['ACT-9', '1-7'])
    expect(plan[1].stage).toEqual(['ACT-9', 'CUSTOM-1'])
  })

  it('活动关卡拆出库存，保留材料和预载标记，与常驻关共用冒号和数字格式', () => {
    expect(splitStageInventoryLabel('SR-6:褐素纤维(库存:100)')).toEqual({
      stageLabel: 'SR-6:褐素纤维',
      inventoryLabel: '库存：100'
    })
    expect(splitStageInventoryLabel('SR-6（预载）:褐素纤维（库存：1200）')).toEqual({
      stageLabel: 'SR-6（预载）:褐素纤维',
      inventoryLabel: '库存：1,200'
    })
    expect(splitStageInventoryLabel('当期剿灭')).toEqual({
      stageLabel: '当期剿灭',
      inventoryLabel: ''
    })
  })

  it('多种活动材料忽略分隔符两侧空格，只显示一个库存前缀', () => {
    const result = splitStageInventoryLabel(' AT-9:固源岩(库存:10) , 装置(库存:0) ')
    expect(result.stageLabel).toBe('AT-9')
    expect(result.inventoryLabel.replace(/\s+/g, ' ')).toBe('库存：固源岩 10 装置 0')
  })

  it('按材料匹配共享库存，只有缺少数量的材料才沿用活动标签', () => {
    const result = splitStageInventoryLabel('AT-9:固源岩(库存:10),装置(库存:2)', [
      { name: '装置', count: 0 },
      { name: '固源岩' }
    ])
    expect(result.inventoryLabel.replace(/\s+/g, ' ')).toBe('库存：固源岩 10 装置 0')
  })
})
