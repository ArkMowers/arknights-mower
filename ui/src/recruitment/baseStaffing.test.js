import { describe, expect, it } from 'vitest'
import { evaluateRecruitmentBase } from './baseStaffing'

function room(id, roomType, label, operators, level = 3) {
  return { room: id, room_type: roomType, label, level, operators }
}

function op(name, overrides = {}) {
  return {
    name,
    mood: 20,
    recorded_mood: 20,
    mood_observed_at: 1793102000,
    mood_source: 'live',
    depletion_rate: null,
    upper_limit: 24,
    lower_limit: 0,
    workaholic: false,
    owned: true,
    phase: 2,
    level: 60,
    ...overrides
  }
}

describe('evaluateRecruitmentBase 基建公招进驻与联动演算', () => {
  it('办公室无人进驻时效率为 0 且显示暂停恢复', () => {
    const result = evaluateRecruitmentBase({
      source: 'live',
      rooms: [room('central', 'control', '控制中枢', [op('八幡海铃'), op('琴柳')])]
    })
    expect(result.synergyOperators).toEqual([])
    expect(result.officeOccupied).toBe(false)
    expect(result.totalEfficiencyPercent).toBe(0)
    expect(result.cycleText).toBe('暂停恢复')
    expect(result.officeOperators).toEqual([])
  })

  it('计算办公室主驻干员与中枢联络加速、公事公办心情减耗联动', () => {
    const result = evaluateRecruitmentBase({
      source: 'live',
      progression_available: true,
      office_level: 3,
      rooms: [
        room('contact', 'office', '人力办公室', [
          op('梓兰', { phase: 1, level: 55, depletion_rate: 0.55 })
        ]),
        room(
          'central',
          'control',
          '控制中枢',
          [op('八幡海铃'), op('玛恩纳', { level: 90 }), op('阿米娅')],
          5
        )
      ]
    })

    // 100% 基础 + 5% 在岗 + 40% 心理学 + 10% 八幡海铃可靠伙伴 = 155%
    expect(result.totalEfficiencyPercent).toBe(155)
    expect(result.totalBonusPercent).toBe(55)
    expect(result.cycleText).toBe('7小时45分')
    expect(result.officeOperators).toHaveLength(1)
    expect(result.officeOperators[0].skills[0].name).toBe('心理学')
    expect(result.officeOperators[0].skills[0].iconUrl).toContain('/building_skill/')
    expect(result.officeOperators[0].rateLabel).toContain('-0.55/h')

    const names = result.synergyOperators.map((item) => item.name)
    expect(names).toContain('八幡海铃')
    expect(names).toContain('玛恩纳')
    expect(result.synergyOperators.find((item) => item.name === '玛恩纳').effectBadge).toContain(
      '办公室心情消耗 -'
    )
    // 页面按 kind 分组显示：speed 直接加速，mood 心情减免，未生效的 active 为 false
    expect(result.synergyOperators.find((item) => item.name === '八幡海铃')).toMatchObject({
      kind: 'speed',
      value: 10,
      active: true
    })
    const mlynar = result.synergyOperators.find((item) => item.name === '玛恩纳')
    expect(mlynar).toMatchObject({ kind: 'mood', active: true })
    expect(mlynar.value).toBeGreaterThan(0)
    expect(result.controlAura.count).toBe(3)
    expect(result.controlAura.reductionPerHour).toBe(0.15)
  })

  it('圣聆初雪与凛御银灰中枢联动：在岗生效 +10%，注意力涣散时失效', () => {
    const active = evaluateRecruitmentBase({
      source: 'live',
      progression_available: true,
      rooms: [
        room('contact', 'office', '人力办公室', [op('圣聆初雪')]),
        room('central', 'control', '控制中枢', [op('凛御银灰', { mood: 16 })], 5)
      ]
    })
    expect(active.totalEfficiencyPercent).toBe(150)
    expect(active.cycleText).toBe('8小时00分')
    expect(active.synergyOperators[0].name).toBe('凛御银灰')
    expect(active.synergyOperators[0].effectBadge).toBe('联络速度 +10%')
    expect(active.synergyOperators[0]).toMatchObject({ kind: 'enabler', value: 10, active: true })

    const exhausted = evaluateRecruitmentBase({
      source: 'live',
      progression_available: true,
      rooms: [
        room('contact', 'office', '人力办公室', [op('圣聆初雪')]),
        room('central', 'control', '控制中枢', [op('凛御银灰', { mood: 0 })], 5)
      ]
    })
    expect(exhausted.totalEfficiencyPercent).toBe(140)
    expect(exhausted.synergyOperators[0].effectBadge).toBe('心情耗尽，技能未生效')
    expect(exhausted.synergyOperators[0]).toMatchObject({
      kind: 'enabler',
      value: 0,
      active: false
    })
  })

  it('琴柳中枢感染力：办公室加成低于 30% 时 +20%，达到 30% 时不叠加', () => {
    const lowOffice = evaluateRecruitmentBase({
      source: 'live',
      progression_available: true,
      rooms: [
        room('contact', 'office', '人力办公室', [op('巡林者', { phase: 0, level: 30 })]),
        room('central', 'control', '控制中枢', [op('琴柳')], 5)
      ]
    })
    // 巡林者 +20% + 5% 常驻 = 25% (<30%) -> 触发琴柳 +20% -> 总计 145%
    expect(lowOffice.totalEfficiencyPercent).toBe(145)
    expect(lowOffice.synergyOperators[0].effectBadge).toBe('联络速度 +20%')

    const highOffice = evaluateRecruitmentBase({
      source: 'live',
      progression_available: true,
      rooms: [
        room('contact', 'office', '人力办公室', [op('艾雅法拉')]),
        room('central', 'control', '控制中枢', [op('琴柳')], 5)
      ]
    })
    // 艾雅法拉 +45% + 5% = 50% (>=30%) -> 不触发琴柳
    expect(highOffice.totalEfficiencyPercent).toBe(150)
    expect(highOffice.synergyOperators[0].effectBadge).toBe('联络加成已达 30%')
    expect(highOffice.synergyOperators[0]).toMatchObject({ kind: 'speed', value: 0, active: false })
  })

  it('凯尔希·思衡托统计其他设施中的罗德岛精英干员联动，满刷新时提示暂停耗心情', () => {
    const result = evaluateRecruitmentBase(
      {
        source: 'live',
        progression_available: true,
        rooms: [
          room('contact', 'office', '人力办公室', [op('凯尔希·思衡托')]),
          room('room_1_1', 'manufacture', '制造站 B101', [op('迷迭香')]),
          room('room_2_3', 'power', '发电站 B203', [op('烛煌')])
        ]
      },
      { full: true, available: 3, capacity: 3 }
    )
    // 100% + 5% + 30% + 2 * 4% = 143%
    expect(result.totalEfficiencyPercent).toBe(143)
    expect(result.officeOperators[0].rateLabel).toBe('刷新次数已满，暂停消耗心情')
    expect(result.synergyOperators.map((item) => item.name)).toEqual(['迷迭香', '烛煌'])
  })

  it('识别宿舍休整中的排班办公室主力并保留森空岛卡池潜能快照', () => {
    const result = evaluateRecruitmentBase({
      source: 'live',
      progression_available: true,
      office_plan: { primaries: ['艾雅法拉'], replacements: ['梓兰'] },
      pool_roster: { char_103_angel: { owned: true, potential: 6 } },
      rooms: [
        room('contact', 'office', '人力办公室', [op('梓兰', { phase: 1, level: 55 })]),
        room('dormitory_1', 'dormitory', '1 号宿舍', [op('艾雅法拉', { mood: 13.5 })], 5)
      ]
    })
    expect(result.restingOperators).toHaveLength(1)
    expect(result.restingOperators[0]).toMatchObject({
      name: '艾雅法拉',
      roomLabel: '1 号宿舍',
      roleLabel: '办公室主力干员'
    })
    expect(result.poolRoster.char_103_angel).toEqual({ owned: true, potential: 6 })
  })
})
