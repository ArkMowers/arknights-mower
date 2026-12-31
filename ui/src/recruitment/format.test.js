import { describe, expect, it } from 'vitest'
import {
  comboKey,
  combinationCandidates,
  clockTime,
  countdownText,
  dialText,
  durationText,
  eventCategory,
  findCombination,
  groupByDay,
  itemIconUrl,
  preferredCombination,
  rangeText,
  rateText,
  starsText,
  avatarUrl,
  valueOrDash
} from './format'

describe('公招展示格式化', () => {
  it('缺失值用横线，真实 0 保留', () => {
    expect(valueOrDash(null)).toBe('—')
    expect(valueOrDash(undefined)).toBe('—')
    expect(rateText(null)).toBe('—')
    expect(rateText(0)).toBe('0.00%')
    expect(rateText(0.125)).toBe('12.50%')
  })

  it('凭证区间和星级计数不伪造精度', () => {
    expect(rangeText({ min: 226, max: 304 })).toBe('226–304')
    expect(rangeText({ min: 6, max: 6 })).toBe('6')
    expect(rangeText(null)).toBe('—')
    expect(starsText(6)).toBe('6★')
    expect(starsText(0)).toBe('—')
  })

  it('时长与倒计时使用玩家用语', () => {
    expect(durationText(540)).toBe('9 小时')
    expect(durationText(230)).toBe('3 小时 50 分')
    expect(durationText(null)).toBe('时长未记录')
    expect(countdownText(10545)).toBe('02:55:45')
    expect(countdownText(-1)).toBeNull()
    expect(dialText(10545)).toBe('2:56')
    expect(dialText(3600)).toBe('1:00')
    expect(dialText(30)).toBe('0:01')
    expect(dialText(0)).toBe('0:00')
    expect(dialText(-1)).toBeNull()
    expect(clockTime(1793030400)).toBe('00:00')
    expect(clockTime(1793030400 + 19 * 3600 + 25 * 60)).toBe('19:25')
    expect(clockTime(1793030406, true)).toBe('00:00:06')
    expect(clockTime(Number.NaN)).toBeNull()
  })

  it('头像与材料图标按名称编码，空名称不产出地址', () => {
    expect(avatarUrl('能天使')).toBe(`/avatar/${encodeURIComponent('能天使')}.webp`)
    expect(itemIconUrl('招聘许可')).toContain('/depot/')
    expect(avatarUrl('')).toBeNull()
    expect(itemIconUrl(null)).toBeNull()
  })

  it('事件按自然日分组，无时间的事件单独成组', () => {
    const events = [
      { id: 2, occurred_at: 1793102400 },
      { id: 1, occurred_at: 1793102400 },
      { id: 3, occurred_at: null }
    ]
    const groups = groupByDay(events)
    expect(groups).toHaveLength(2)
    expect(groups[0].rows.map((row) => row.id)).toEqual([2, 1])
    expect(groups[1].date).toBeNull()
  })

  it('事件跨北京时间午夜时按两天分组', () => {
    const groups = groupByDay([
      { occurred_at: Date.parse('2026-10-29T16:01:00Z') / 1000 },
      { occurred_at: Date.parse('2026-10-29T15:59:00Z') / 1000 }
    ])
    expect(groups.map((group) => group.date)).toEqual(['2026/10/30', '2026/10/29'])
  })

  it('组合键忽略 tag 顺序，本地选择能精确命中组合', () => {
    const combo = { tags: ['输出', '高级资深干员'], stars: 6, candidates: [] }
    expect(comboKey(['高级资深干员', '输出'])).toBe(comboKey(combo.tags))
    expect(findCombination([combo], ['输出', '高级资深干员'])).toBe(combo)
    expect(findCombination([combo], ['输出'])).toBeNull()
  })

  it('推荐组合优先采用求解器选择，否则取保底最高且 tag 最少的组合', () => {
    const six = { tags: ['高级资深干员', '输出'], stars: 6, candidates: [] }
    const sixSingle = { tags: ['高级资深干员'], stars: 6, candidates: [] }
    const four = { tags: ['治疗'], stars: 4, candidates: [] }
    const item = { combinations: [four, six, sixSingle], recommended: null }
    expect(preferredCombination(item)).toBe(sixSingle)
    expect(preferredCombination({ combinations: [four], recommended: six })).toBe(six)
    expect(preferredCombination(null)).toBeNull()
  })

  it('候选去重并限制展示数量', () => {
    const rows = combinationCandidates(
      {
        candidates: [
          { char_id: 'a', name: '干员甲' },
          { char_id: 'a', name: '干员甲' },
          { char_id: 'b', name: '干员乙' },
          { name: '干员丙' }
        ]
      },
      2
    )
    expect(rows.map((row) => row.name)).toEqual(['干员甲', '干员乙'])
    expect(combinationCandidates(null)).toEqual([])
  })

  it('事件分类用于记录筛选', () => {
    expect(eventCategory('tags_observed')).toBe('tags')
    expect(eventCategory('result_observed')).toBe('results')
    expect(eventCategory('refresh_confirmed')).toBe('refresh')
    expect(eventCategory('start_confirmed')).toBe('starts')
    expect(eventCategory('decision')).toBe('manual')
    expect(eventCategory('slot_observed')).toBe('other')
  })
})
