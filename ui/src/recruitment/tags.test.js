import { describe, expect, it } from 'vitest'
import {
  KNOWN_TAGS,
  RARE_TAGS,
  groupTagsByCategory,
  isRareTag,
  rareShortName,
  sortTags,
  tagCategory,
  tagCategoryLabel
} from './tags'

describe('公招 tag 分类', () => {
  it('把稀有、职业、位置与词缀分开，未知 tag 归入词缀', () => {
    expect(tagCategory('高级资深干员')).toBe('qualification')
    expect(tagCategory('新手')).toBe('qualification')
    expect(tagCategory('近卫干员')).toBe('profession')
    expect(tagCategory('近战位')).toBe('position')
    expect(tagCategory('输出')).toBe('ability')
    expect(tagCategory('尚未收录的tag')).toBe('ability')
    expect(tagCategoryLabel('支援机械')).toBe('词缀')
  })

  it('稀有标签保留专名缩写', () => {
    expect(rareShortName('高级资深干员')).toBe('高资')
    expect(rareShortName('输出')).toBe('输出')
    expect(isRareTag('支援机械')).toBe(true)
    expect(isRareTag('近战位')).toBe(false)
  })

  it('分组保持稀有优先、组内按名称稳定排序', () => {
    const groups = groupTagsByCategory(['输出', '医疗干员', '高级资深干员', '近战位'])
    expect(groups.map((group) => group.key)).toEqual([
      'qualification',
      'profession',
      'position',
      'ability'
    ])
    expect(groups[1].tags).toEqual(['医疗干员'])
    expect(groupTagsByCategory(['新手'])[0].label).toBe('资质')
    expect(sortTags(['输出', '高级资深干员', '近战位'])[0]).toBe('高级资深干员')
  })

  it('内置兜底 tag 覆盖当前公开招募的全部 29 个 tag 且不重复', () => {
    expect(KNOWN_TAGS).toHaveLength(29)
    expect(new Set(KNOWN_TAGS).size).toBe(29)
    expect(KNOWN_TAGS).toEqual(expect.arrayContaining([...RARE_TAGS, '新手', '元素', '近战位']))
  })
})
