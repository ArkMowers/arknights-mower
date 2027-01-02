import { beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, ref } from 'vue'
import { polyphonic } from 'pinyin-pro'
import { pinyin_match } from './common'
import { annotateBasementSkills, filterBasementSkills } from './basementSkills'

vi.mock('pinyin-pro', async (importOriginal) => {
  const original = await importOriginal()
  return { ...original, polyphonic: vi.fn(original.polyphonic) }
})

function row(skillname, des = '', roomType = '贸易站') {
  return { skillname, des, roomType, skill_key: 0, skill_level: 0 }
}

function operators(...skills) {
  return annotateBasementSkills([{ name: '旅骨', child_skill: skills }], null)
}

function selected(items, description, filters = {}) {
  return filterBasementSkills(items, { description, ...filters }).flatMap((item) => item.childSkill)
}

beforeEach(() => vi.clearAllMocks())

describe('基建技能搜索', () => {
  it('按顺序跨名称和描述找字，不复用同一位置，也不搜索标记', () => {
    const items = operators(
      row('工效模范', '副产品概率提升<@cc.vup>+20%</>'),
      row('物流', '贸易站订单效率+30%'),
      row('储备', '心情每小时消耗-0.25')
    )
    const [first, second, third] = items[0].childSkill
    expect(selected(items, '效 率')).toEqual([first, second])
    expect(selected(items, '贸站')).toEqual([second])
    expect(selected(items, '贸贸')).toEqual([])
    expect(selected(items, '+ 2 %')).toEqual([first])
    expect(selected(items, '心耗-0.25')).toEqual([third])
    expect(selected(items, 'vup')).toEqual([])
    expect(selected(items, '率效')).toEqual([])
  })

  it('中间音节取首个完整读音，末音节才允许前缀', () => {
    const items = operators(row('度日'), row('旅骨'))
    expect(selected(items, 'duori')).toEqual([])
    expect(selected(items, 'duo')).toEqual([items[0].childSkill[0]])
    expect(selected(items, 'du r')).toEqual([items[0].childSkill[0]])
    expect(selected(items, 'lg')).toEqual([])
    for (const query of ['lv', 'LÜ', 'lüg', 'lV GU']) {
      expect(selected(items, query)).toEqual([items[0].childSkill[1]])
    }
    expect(selected(items, 'lu')).toEqual([])
    expect(selected(items, '旅', { name: 'lg' })).toEqual([items[0].childSkill[1]])
  })

  it('用原匹配器逐项对照多音字、字母、跳字、缩写和回退查询', () => {
    const items = operators(
      row('度日'),
      row('得力'),
      row('劲头'),
      row('和音'),
      row('旅骨', '效率+20%'),
      row('旅Viviana'),
      row('女旅'),
      row('V旅'),
      row('贸易站', '订单效率<@cc.vup>+30%</>'),
      row('仓库', '仓储容量')
    )
    for (const query of [
      'lvgu',
      'LÜ GU',
      'lüv',
      'lvvi',
      'vLV',
      'nvLÜ',
      'nülv',
      'lvv',
      'Lü',
      'duori',
      'duri',
      'duo',
      'deili',
      'jinGtou',
      'huoyin',
      'maoyiz',
      'my',
      'xiaolv',
      'xin',
      'l',
      'v',
      'm',
      '心情',
      '贸 站',
      '仓仓',
      '订单xiao',
      'V 旅',
      '20%',
      'vup',
      'a'.repeat(33)
    ]) {
      const expected = items[0].childSkill.filter((skill) => {
        const text = skill.skillname + ' ' + skill.des.replace(/<[^>]*>/g, '')
        return text.includes(query) || pinyin_match(text, query, { precision: 'every' })
      })
      expect(selected(items, query), query).toEqual(expected)
    }
  })

  it('空查询、中文查询和冷启动单个字母不建读音索引，后续输入复用同一份', () => {
    const items = operators(row('贸易站'), row('制造站'))
    for (const query of ['', '制造', 'z']) selected(items, query)
    expect(polyphonic).not.toHaveBeenCalled()
    const counts = ['zh', 'zhi', 'zhiz', 'zhi', 'z', ''].map(
      (query) => selected(items, query).length
    )
    expect(counts).toEqual([2, 1, 1, 1, 2, 2])
    expect(polyphonic).toHaveBeenCalledTimes(1)
  })

  it('保留技能引用和行跨度，设施或状态变化时取当前值', () => {
    const items = operators(row('贸易站'), row('制造站', '', '制造站'), row('贸易站'))
    const [first, , last] = items[0].childSkill
    const result = filterBasementSkills(items, { description: 'maoyi' })
    expect(result[0].span).toBe(2)
    expect(result[0].childSkill[0]).toBe(first)
    expect(result[0].childSkill[1]).toBe(last)
    first.status = 'active'
    expect(selected(items, 'maoyi', { status: 'active' })).toEqual([first])
    expect(selected(items, 'maoyi', { facility: '制造站' })).toEqual([])
    expect(selected(items, 'maoyi', { ownership: 'owned' })).toEqual([])
    expect(items[0].childSkill).toHaveLength(3)
  })

  it('同长度的目录、描述和练度更新后不再返回旧行', () => {
    const catalog = ref([{ name: '旅骨', child_skill: [row('专注', '贸易站')] }])
    const snapshot = ref(null)
    const items = computed(() => annotateBasementSkills(catalog.value, snapshot.value))
    const result = computed(() => selected(items.value, 'maoyizhan'))
    const original = result.value[0]
    expect(original.status).toBe('unknown')
    catalog.value = [{ name: '旅骨', child_skill: [row('专注', '制造站')] }]
    expect(result.value).toEqual([])
    catalog.value[0].child_skill[0].des = '贸易站'
    expect(result.value[0]).not.toBe(original)
    snapshot.value = {
      has_data: true,
      operators: [
        { name: '旅骨', owned: true, skills: [{ skill_key: 0, skill_level: 0, status: 'active' }] }
      ]
    }
    expect(result.value[0].status).toBe('active')
    const same = items.value
    same[0].childSkill[0].des = '制造站'
    expect(selected(same, 'maoyizhan')).toEqual([])
    same[0].childSkill[0] = row('贸易站')
    expect(selected(same, '贸易')).toEqual([same[0].childSkill[0]])
  })

  it('先排除设施、持有及解锁条件不符的技能，再为候选行建立读音表', () => {
    const items = operators(row('贸易站'), row('制造站', '', '制造站'), row('回收站'))
    const [trade, factory, recycle] = items[0].childSkill
    trade.status = 'active'
    factory.status = 'active'
    recycle.status = 'locked'
    expect(selected(items, '站')).toHaveLength(3)
    expect(selected(items, 'zh', { ownership: 'owned' })).toEqual([])
    expect(selected(items, 'zh', { status: 'replaced' })).toEqual([])
    expect(polyphonic).not.toHaveBeenCalled()
    expect(selected(items, '站')).toHaveLength(3)

    const filters = { facility: '贸易站', status: 'active' }
    expect(selected(items, 'zh', filters)).toEqual([trade])
    expect(polyphonic).toHaveBeenCalledTimes(1)
    expect(polyphonic.mock.calls[0][0]).not.toMatch(/[制回]/)
    expect(selected(items, 'z')).toEqual([trade, factory, recycle])
    expect(polyphonic).toHaveBeenCalledTimes(1)
    expect(selected(items, 'zh')).toEqual([trade, factory, recycle])
    expect(polyphonic).toHaveBeenCalledTimes(2)
    expect(selected(items, 'zh', filters)).toEqual([trade])
    expect(polyphonic).toHaveBeenCalledTimes(2)

    recycle.status = 'active'
    expect(selected(items, 'zh', filters)).toEqual([trade, recycle])
    factory.skillname = '宿舍'
    expect(selected(items, 'zh', filters)).toEqual([trade, recycle])
    expect(selected(items, 'zh')).toEqual([trade, recycle])
    expect(selected(items, 'sushe')).toEqual([factory])
  })

  it('同一技能对象出现多次时保留行数并复用读音', () => {
    const items = operators(row('贸易站'))
    const [trade] = items[0].childSkill
    items[0].childSkill.push(trade)
    expect(selected(items, 'maoy')).toEqual([trade, trade])
    expect(selected(items, 'maoyi')).toEqual([trade, trade])
    expect(polyphonic).toHaveBeenCalledTimes(1)
  })

  it('未覆盖字符保留原拼音行为，提前排除的异常数据不会阻断查询', () => {
    const items = operators(row('ā😀旅骨'))
    expect(selected(items, 'alv')).toHaveLength(1)
    items[0].childSkill.push(row('异常', null, '制造站'))
    expect(selected(items, '旅骨', { facility: '贸易站' })).toHaveLength(1)
    expect(selected(items, 'lv', { facility: '贸易站' })).toHaveLength(1)
  })
})
