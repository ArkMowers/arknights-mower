import { describe, expect, it } from 'vitest'
import {
  POOL_TAG_GROUPS,
  RECRUIT_POOL,
  analyzeSlotPool,
  calculateRecruitCombinations
} from './calculator'

describe('公招标签组合计算', () => {
  it('从内置招募名单按标签分类', () => {
    expect(RECRUIT_POOL.length).toBeGreaterThan(150)
    expect(POOL_TAG_GROUPS.map((group) => group.key)).toEqual([
      'qualification',
      'profession',
      'position',
      'ability'
    ])
  })

  it('无高级资深干员时排除六星，四星保底组合仍可有五星候选', () => {
    const combos = calculateRecruitCombinations(['召唤', '辅助干员', '生存', '重装干员'])
    // 豆苗入池后，单选召唤保底 4★（豆苗 + 梅尔）
    const singleSummon = combos.find((row) => row.key === '9h:召唤')
    expect(singleSummon.guaranteedStars).toBe(4)
    expect(singleSummon.minCandidateCount).toBe(1)
    expect(singleSummon.candidates).toHaveLength(2)
    expect(singleSummon.advice).toContain('2 位干员')
    expect(singleSummon.candidates.every((op) => op.stars !== 6)).toBe(true)

    // 召唤＋辅助干员 09:00 唯一锁 5★ 梅尔
    const mayerLock = combos.find((row) => row.key === '9h:召唤+辅助干员')
    expect(mayerLock.guaranteedStars).toBe(5)
    expect(mayerLock.candidates.map((op) => op.name)).toEqual(['梅尔'])

    // 生存＋重装干员 09:00 唯一锁公招专属 5★ 火神
    const vulcanLock = combos.find((row) => row.key === '9h:生存+重装干员')
    expect(vulcanLock.guaranteedStars).toBe(5)
    expect(vulcanLock.candidates.map((op) => op.name)).toEqual(['火神'])
  })

  it('同一批标签分别计算 9 小时的五星组合和 3 小时 50 分钟的支援机械组合', () => {
    const nuker = calculateRecruitCombinations(['爆发', '狙击干员', '特种干员'], {
      char_376_therex: { owned: false, potential: null }
    })
    const firewatchLock = nuker.find((row) => row.key === '9h:爆发+狙击干员')
    expect(firewatchLock.guaranteedStars).toBe(5)
    expect(firewatchLock.candidates.map((op) => op.name)).toEqual(['守林人'])

    const robotSnipe = nuker.find((row) => row.mode === '3h50' && row.tags.includes('特种干员'))
    expect(robotSnipe).toBeTruthy()
    expect(robotSnipe.durationLabel).toBe('03:50')
    expect(robotSnipe.candidates.map((op) => op.name)).toEqual(['THRM-EX'])
    expect(robotSnipe.candidates[0].unowned).toBe(true)

    const elemental = calculateRecruitCombinations(['元素'])
    expect(elemental[0].mode).toBe('3h50')
    expect(elemental[0].candidates[0].name).toBe('PhonoR-0')
  })

  it('高级资深干员组合标记 9 小时必得并合并森空岛持有与满潜信息', () => {
    const combos = calculateRecruitCombinations(['高级资深干员', '生存', '近战位'], {
      char_311_mudrok: { owned: false, potential: null },
      char_017_huang: { owned: true, potential: 6 }
    })
    expect(combos[0].guaranteedStars).toBe(6)
    expect(combos[0].sureLock).toBe(true)
    const mudrock = combos[0].candidates.find((op) => op.name === '泥岩')
    const blaze = combos[0].candidates.find((op) => op.name === '煌')
    expect(mudrock?.unowned).toBe(true)
    expect(blaze?.fullPotential).toBe(true)
  })

  it('没有招募时长或短时招募时，未选标签不声称保底三星', () => {
    for (const duration_minutes of [null, 230]) {
      const state = analyzeSlotPool({ selected_tags: [], duration_minutes })
      expect(state.guaranteedStars).toBeNull()
      expect(state.note).toBe('未选标签')
    }
    expect(analyzeSlotPool({ selected_tags: [], duration_minutes: 540 }).guaranteedStars).toBe(3)
  })

  it('公招位显示已选标签的候选或空闲时的推荐组合', () => {
    const recruitingSlot = analyzeSlotPool({
      state: 'recruiting',
      selected_tags: ['快速复活'],
      duration_minutes: 540
    })
    expect(recruitingSlot.kind).toBe('selected')
    expect(recruitingSlot.guaranteedStars).toBe(4)
    expect(recruitingSlot.candidates.map((op) => op.name)).toContain('砾')

    const availableSlot = analyzeSlotPool({
      state: 'available',
      tags: [{ tag: '高级资深干员' }, { tag: '输出' }, { tag: '近战位' }]
    })
    expect(availableSlot.kind).toBe('available_preview')
    expect(availableSlot.guaranteedStars).toBe(6)
    expect(availableSlot.badge).toBe('6★ 必得')
  })

  it('仅在时长和已选标签都匹配时显示保底', () => {
    for (const [tag, duration_minutes] of [
      ['支援机械', 540],
      ['高级资深干员', 230],
      ['特种干员', null]
    ]) {
      expect(analyzeSlotPool({ tags: [tag], selected_tags: [tag], duration_minutes })).toBeNull()
    }
    expect(
      analyzeSlotPool({ selected_tags: ['特种干员'], duration_minutes: 230 }).guaranteedStars
    ).toBe(1)
    expect(analyzeSlotPool({ selected_tags: ['新手'], duration_minutes: 60 }).guaranteedStars).toBe(
      2
    )
  })
})
