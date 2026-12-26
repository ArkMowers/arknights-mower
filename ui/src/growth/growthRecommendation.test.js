import { describe, expect, it } from 'vitest'
import {
  RECOMMEND_SORT_OPTIONS,
  compareRecommendedCards,
  operatorSkillRows,
  recommendationScore,
  hasRemainingTarget,
  recommendedTarget,
  remainingLevelTarget,
  remainingModuleRate,
  remainingModuleTargets,
  remainingSkillRate,
  remainingSkillTargets,
  sortRecommendedCards,
  surveyModuleRate,
  surveySkillRate
} from './growthRecommendation'

function operator(overrides = {}) {
  return {
    char_id: 'char_test',
    name: '测试干员',
    rarity: 6,
    elite: 2,
    level: 60,
    skill_levels: [0, 0, 0],
    skill_names: [],
    recommendations: [],
    modules: [],
    ...overrides
  }
}

function survey(overrides = {}) {
  return {
    skills: [
      { index: 0, current: 0, rate: 10 },
      { index: 1, current: 0, rate: 80 },
      { index: 2, current: 0, rate: 45 }
    ],
    modules: [],
    ...overrides
  }
}

describe('公开样本读数', () => {
  it('按技能索引与模组 id 取公开比例', () => {
    expect(surveySkillRate(survey(), 1)).toBe(80)
    expect(surveySkillRate(survey(), 9)).toBeNull()
    expect(surveyModuleRate({ modules: [{ id: 'm1', rate: 66.6 }] }, 'm1')).toBe(66.6)
    expect(surveyModuleRate({ modules: [] }, 'm1')).toBeNull()
  })
})

describe('全部技能行', () => {
  it('优先用推荐行真名，其次 skill_names，最后序数回退', () => {
    const rows = operatorSkillRows(
      operator({
        skill_levels: [3, 0, 1],
        skill_names: ['一技能·真名一', '二技能·真名二'],
        recommendations: [{ skill_index: 2, skill_name: '三技能·真名三', current_level: 1 }]
      })
    )
    expect(rows.map((row) => row.name)).toEqual(['一技能·真名一', '二技能·真名二', '三技能·真名三'])
    expect(rows.map((row) => row.current)).toEqual([3, 0, 1])
  })

  it('没有 skill_names 与推荐行时回退为序数技能名', () => {
    expect(operatorSkillRows(operator({ skill_levels: [0, 0] })).map((row) => row.name)).toEqual([
      '一技能',
      '二技能'
    ])
  })
})

describe('剩余目标', () => {
  it('remainingSkillTargets 只保留未专三技能', () => {
    const targets = remainingSkillTargets(
      operator({
        recommendations: [
          { skill_index: 0, skill_name: '一技能', current_level: 2 },
          { skill_index: 1, skill_name: '二技能', current_level: 3 }
        ]
      }),
      survey()
    )
    expect(targets.map((target) => target.index)).toEqual([0])
    expect(targets[0]).toMatchObject({ kind: 'skill', current: 2, rate: 10 })
  })

  it('remainingModuleTargets 只保留未满级模组', () => {
    const targets = remainingModuleTargets(
      operator({
        modules: [
          { id: 'mod_a', type: 'EXE-X', current_level: 1, max_level: 3 },
          { id: 'mod_b', type: 'EXE-Y', current_level: 3, max_level: 3 }
        ]
      }),
      { modules: [{ id: 'mod_a', rate: 12 }] }
    )
    expect(targets).toHaveLength(1)
    expect(targets[0]).toMatchObject({
      kind: 'module',
      id: 'mod_a',
      current: 1,
      target: 3,
      rate: 12
    })
  })
})

describe('剩余等级目标', () => {
  it.each([
    [1, 0, 30],
    [2, 0, 30],
    [3, 1, 55],
    [4, 2, 70],
    [5, 2, 80],
    [6, 2, 90]
  ])('%i 星干员满级后退出等级推荐，少一级时仍有等级目标', (rarity, elite, level) => {
    expect(remainingLevelTarget(operator({ rarity, elite, level }))).toBeNull()
    const unfinished = operator({ rarity, elite, level: level - 1, skill_levels: [3] })
    expect(remainingLevelTarget(unfinished)).toMatchObject({
      kind: 'level',
      elite,
      level,
      currentElite: elite,
      currentLevel: level - 1
    })
    expect(hasRemainingTarget(unfinished, 'level')).toBe(true)
    expect(hasRemainingTarget(unfinished, 'mastery')).toBe(false)
  })

  it('优先使用资源的最终精英阶段及等级上限，而不是套用星级或较低的阶段上限', () => {
    expect(
      remainingLevelTarget(
        operator({ rarity: 6, elite: 2, level: 70, max_phase: 2, max_level: 70 })
      )
    ).toBeNull()
    expect(
      remainingLevelTarget(
        operator({ rarity: 6, elite: 1, level: 80, max_phase: 2, max_level: 90 })
      )
    ).toMatchObject({ elite: 2, level: 90 })
    expect(
      remainingLevelTarget(
        operator({ rarity: 1, elite: 0, level: 30, max_phase: 0, max_level: 30 })
      )
    ).toBeNull()
  })

  it('旧快照优先读满级目标，未知星级且没有资源上限时不猜测', () => {
    const op = operator({
      rarity: 6,
      elite: 2,
      level: 75,
      level_goals: [{ id: 'elite2_max', elite: 2, level: 75 }]
    })
    expect(remainingLevelTarget(op)).toBeNull()
    expect(remainingLevelTarget(operator({ max_phase: null, max_level: 90 }))).toMatchObject({
      elite: 2,
      level: 90
    })
    expect(remainingLevelTarget(operator({ rarity: 0 }))).toBeNull()
    expect(remainingLevelTarget(null)).toBeNull()
  })
})

describe('推荐目标', () => {
  it('模组排序只推荐剩余模组，即使技能的专三率更高', () => {
    const op = operator({
      recommendations: [{ skill_index: 0, skill_name: '技能', current_level: 0 }],
      modules: [
        { id: 'mod_done', type: 'EXE-X', current_level: 3, max_level: 3 },
        { id: 'mod_y', type: 'EXE-Y', current_level: 0, max_level: 3 },
        { id: 'mod_d', type: 'EXE-D', current_level: 1, max_level: 3 }
      ]
    })
    const samples = survey({
      skills: [{ index: 0, rate: 99 }],
      modules: [
        { id: 'mod_done', rate: 98 },
        { id: 'mod_y', rate: 40 },
        { id: 'mod_d', rate: 70 }
      ]
    })
    expect(recommendedTarget(op, samples, 'module')).toMatchObject({
      kind: 'module',
      id: 'mod_d',
      current: 1,
      rate: 70
    })
    expect(recommendationScore(op, samples, 'module')).toBe(70)
  })

  it('模组排序缺少模组样本时不使用技能专三率', () => {
    const op = operator({
      recommendations: [{ skill_index: 0, skill_name: '技能', current_level: 0 }],
      modules: [{ id: 'mod_y', type: 'EXE-Y', current_level: 0, max_level: 3 }]
    })
    expect(recommendedTarget(op, survey(), 'module')).toBeNull()
    expect(recommendationScore(op, survey(), 'module')).toBeNull()
  })

  it('取未专三技能里公开专三率最高者，而不是全部技能里的最高值', () => {
    const op = operator({
      skill_levels: [0, 3, 0],
      recommendations: [
        { skill_index: 0, skill_name: '一技能', current_level: 0 },
        { skill_index: 2, skill_name: '三技能', current_level: 0 }
      ]
    })
    // 二技能公开率 95 已专三，不能作为推荐理由；剩余技能里三技能 59.5 最高。
    const rates = [5.9, 95.1, 59.5]
    const result = recommendedTarget(op, { skills: rates.map((rate, index) => ({ index, rate })) })
    expect(result).toMatchObject({ kind: 'skill', index: 2, name: '三技能', rate: 59.5 })
    expect(recommendationScore(op, { skills: rates.map((rate, index) => ({ index, rate })) })).toBe(
      59.5
    )
  })

  it('剩余技能都没有公开样本时回退到未满模组', () => {
    const op = operator({
      recommendations: [{ skill_index: 0, skill_name: '一技能', current_level: 0 }],
      modules: [{ id: 'mod_a', type: 'LOR-D', current_level: 0, max_level: 3 }]
    })
    expect(
      recommendedTarget(op, {
        skills: [{ index: 0, rate: null }],
        modules: [{ id: 'mod_a', rate: 71.5 }]
      })
    ).toMatchObject({ kind: 'module', id: 'mod_a', rate: 71.5 })
  })

  it('hasRemainingTarget 只看本地剩余目标，不依赖公开样本', () => {
    expect(
      hasRemainingTarget(operator({ recommendations: [{ skill_index: 0, current_level: 1 }] }))
    ).toBe(true)
    expect(
      hasRemainingTarget(operator({ modules: [{ id: 'm', current_level: 0, max_level: 3 }] }))
    ).toBe(true)
    expect(hasRemainingTarget(operator({ skill_levels: [3] }))).toBe(false)
  })

  it('全部练完或没有公开样本时没有推荐目标', () => {
    const done = operator({
      skill_levels: [3, 3],
      modules: [{ id: 'mod_a', current_level: 3, max_level: 3 }]
    })
    expect(recommendedTarget(done, survey())).toBeNull()
    const noSamples = operator({ recommendations: [{ skill_index: 0, current_level: 0 }] })
    expect(recommendedTarget(noSamples, { skills: [{ index: 0, rate: null }] })).toBeNull()
  })
})

describe('剩余比例与排序', () => {
  const cards = [
    {
      operator: operator({ char_id: 'a', name: '甲', rarity: 6, elite: 2, level: 90 }),
      survey: { skills: [{ index: 0, rate: 20 }], modules: [{ id: 'mod_a', rate: 91 }] }
    },
    {
      operator: operator({ char_id: 'b', name: '乙', rarity: 5, elite: 1, level: 70 }),
      survey: { skills: [{ index: 0, rate: 60 }], modules: [] }
    },
    {
      operator: operator({ char_id: 'c', name: '丙', rarity: 4, elite: 2, level: 40 }),
      survey: { skills: [], modules: [{ id: 'mod_c', rate: 30 }] }
    }
  ]
  cards[0].operator.recommendations = [{ skill_index: 0, current_level: 0 }]
  cards[0].operator.modules = [{ id: 'mod_a', current_level: 0, max_level: 3 }]
  cards[1].operator.recommendations = [{ skill_index: 0, current_level: 0 }]
  cards[2].operator.modules = [{ id: 'mod_c', current_level: 0, max_level: 3 }]

  it('剩余专三率只统计未专三技能', () => {
    expect(remainingSkillRate(cards[0].operator, cards[0].survey)).toBe(20)
    expect(remainingSkillRate(cards[2].operator, cards[2].survey)).toBeNull()
  })

  it('剩余模组解锁率只统计未满模组', () => {
    expect(remainingModuleRate(cards[0].operator, cards[0].survey)).toBe(91)
    expect(remainingModuleRate(cards[1].operator, cards[1].survey)).toBeNull()
  })

  it('默认按剩余专三率排序，只有模组的干员排在最后', () => {
    expect(sortRecommendedCards(cards, 'mastery').map((card) => card.operator.char_id)).toEqual([
      'b',
      'a',
      'c'
    ])
  })

  it('切到剩余模组解锁率后按模组比例排序', () => {
    expect(sortRecommendedCards(cards, 'module').map((card) => card.operator.char_id)).toEqual([
      'a',
      'c',
      'b'
    ])
  })

  it('稀有度与等级排序保持已有限定条件', () => {
    expect(sortRecommendedCards(cards, 'rarity').map((card) => card.operator.char_id)).toEqual([
      'a',
      'b',
      'c'
    ])
    expect(sortRecommendedCards(cards, 'level').map((card) => card.operator.char_id)).toEqual([
      'a',
      'c',
      'b'
    ])
    expect(compareRecommendedCards(cards[1], cards[0], 'mastery')).toBeLessThan(0)
  })

  it('排序条件文案与用户口径一致', () => {
    expect(RECOMMEND_SORT_OPTIONS.map((option) => option.value)).toEqual([
      'mastery',
      'module',
      'rarity',
      'level'
    ])
    expect(RECOMMEND_SORT_OPTIONS.map((option) => option.label)).toEqual([
      '剩余专三率',
      '剩余模组解锁率',
      '稀有度',
      '等级'
    ])
  })
})

describe('值得练排序的样本与同分处理', () => {
  function card(name, skillRate, moduleRate = null) {
    return {
      operator: operator({
        name,
        recommendations: [{ skill_index: '0', current_level: 1 }],
        modules: [{ id: 'mod', current_level: 0, max_level: 3 }]
      }),
      survey: {
        skills: [{ index: 0, rate: skillRate }],
        modules: [{ id: 'mod', rate: moduleRate }]
      }
    }
  }

  it('零比例排在缺样本之前，专三率和模组解锁率分别排除已练完的目标', () => {
    const a = card('阿', 99, 0)
    const b = card('白', 0, 99)
    a.operator.recommendations[0].current_level = 3
    b.operator.modules[0].current_level = 3
    expect(sortRecommendedCards([a, b])).toEqual([b, a])
    expect(sortRecommendedCards([b, a], 'module')).toEqual([a, b])
    expect(hasRemainingTarget(a.operator)).toBe(true)
    a.operator.modules[0].current_level = 3
    expect(hasRemainingTarget(a.operator)).toBe(false)
  })

  it('等级相同时优先比较默认推荐比例，稀有度相同时先按中文名称排列', () => {
    const a = card('阿', 10, 90)
    const b = card('白', null, 70)
    const c = card('白', 80)
    const cards = [b, a, c]
    expect(sortRecommendedCards(cards, 'level')).toEqual([c, b, a])
    expect(sortRecommendedCards(cards, 'rarity')).toEqual([a, c, b])
    expect(compareRecommendedCards(b, a, 'level')).toBeLessThan(0)
    expect(compareRecommendedCards(b, a, 'rarity')).toBeGreaterThan(0)
    expect(cards).toEqual([b, a, c])
  })

  it('每次排序独立读取练度和样本，完全相同时保留输入顺序及卡片引用', () => {
    const a = card('白', 80)
    const b = card('白', 60)
    const cards = [b, a]
    expect(sortRecommendedCards(cards)[0]).toBe(a)
    b.survey.skills[0].rate = 80
    expect(sortRecommendedCards(cards)[0]).toBe(b)
    b.operator.recommendations[0].current_level = 3
    expect(sortRecommendedCards(cards)[0]).toBe(a)
    expect(sortRecommendedCards([])).toEqual([])
  })

  it('技能名缺失时沿用快照和序数，公开比例为零仍可推荐', () => {
    const op = operator({
      skill_names: ['旧名', '二技能真名'],
      recommendations: [
        { skill_index: 0, skill_name: '新名', current_level: 1 },
        { skill_index: 1, current_level: 2 },
        { skill_index: 2, current_level: 0 }
      ]
    })
    const sample = { skills: [{ index: 2, rate: 0 }] }
    expect(remainingSkillTargets(op, sample).map((row) => row.name)).toEqual([
      '新名',
      '二技能真名',
      '三技能'
    ])
    expect(recommendedTarget(op, sample)).toMatchObject({ index: 2, rate: 0 })
  })

  it('一次排序中每张卡片的单项比例最多读取一次', () => {
    let reads = 0
    const cards = [15, 75, 45, 10, 60].map((rate) => {
      const entry = card(String(rate), rate)
      entry.survey.skills[0] = {
        index: 0,
        get rate() {
          reads++
          return rate
        }
      }
      return entry
    })
    expect(sortRecommendedCards(cards).map((entry) => entry.operator.name)).toEqual([
      '75',
      '60',
      '45',
      '15',
      '10'
    ])
    expect(reads).toBeLessThanOrEqual(cards.length)
  })
})
