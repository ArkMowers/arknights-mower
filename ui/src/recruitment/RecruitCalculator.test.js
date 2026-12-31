import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import RecruitCalculator from './RecruitCalculator.vue'
import { byRarity, tagGroups } from './calculatorView'

async function renderCalc(props = {}, act) {
  let instance
  const app = createSSRApp(
    {
      ...RecruitCalculator,
      setup(innerProps, context) {
        instance = RecruitCalculator.setup(innerProps, context)
        if (act) act(instance)
        return instance
      }
    },
    props
  )
  const html = await renderToString(app)
  return { html, instance }
}

describe('公招计算', () => {
  it('读取公招位和干员数据前保留导入与筛选的位置，缺少标签时不能导入', async () => {
    const { html } = await renderCalc({}, (v) => (v.menu.value = 'filter'))
    const imports = html.slice(
      html.indexOf('aria-label="公招位"'),
      html.indexOf('class="mainTags"')
    )
    expect(imports.match(/data-slot="[1-4]"/g)).toEqual(
      [1, 2, 3, 4].map((i) => 'data-slot="' + i + '"')
    )
    expect(imports.match(/<button[^>]*\bdisabled\b/g)).toHaveLength(4)
    expect(html).toMatch(/<button[^>]*\bdisabled\b[^>]*>含未持有/)
  })

  it('显示初始标签、公招位导入和未持有标记', async () => {
    const { html, instance } = await renderCalc({
      initialTags: ['生存', '重装干员', '输出'],
      slots: [
        {
          slot: 1,
          state: 'available',
          tags: [{ tag: '高级资深干员' }, { tag: '治疗' }, { tag: '重装干员' }]
        }
      ],
      poolRoster: {
        char_163_hpsts: { owned: false, potential: null },
        char_209_ardign: { owned: true, potential: 6 }
      }
    })

    expect(instance.selectedTags.value).toEqual(['生存', '重装干员', '输出'])
    expect(html).toContain('aria-label="查询方式"')
    expect(html).toContain('公招位')
    expect(html).toContain('1 号位')
    expect(html).toContain('高级资深干员、治疗、重装干员')
    expect(html).toContain('每组最多 3 个标签')
    expect(html).toContain('火神')
    const vulcan = html.split('</button>').find((row) => row.includes('火神'))
    expect(vulcan).toMatch(/data-tip="未持有"[^>]*>NEW<\/span>/)
    expect(html).toContain('标签全部保留时，最低为5星')
    expect(html).not.toContain('<details')
    expect(html).not.toContain('预设组合')
    expect(html).not.toContain('公开招募机制速查')
    expect(html).not.toContain('资质词条保护法则')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('每组按星级完整展示名单，筛选含未持有的组合时仍保留整组干员', async () => {
    const { html, instance } = await renderCalc({ initialTags: ['高级资深干员', '近战位'] })
    expect(html).not.toMatch(/09:00|查看其余/)
    const combo = instance.allCombinations.value.find((item) => item.candidates.length > 4)
    const groups = instance.comboGroups.value
    expect(html.match(/class="cellOp/g)).toHaveLength(
      groups.reduce((n, g) => n + g.candidates.length, 0)
    )
    for (const group of groups) {
      const levels = group.grades.map((r) => r.stars)
      expect(levels).toEqual([...levels].sort())
    }
    const last = combo.candidates.at(-1)
    const { instance: filtered } = await renderCalc(
      { initialTags: combo.tags, poolRoster: { [last.charId]: { owned: false } } },
      (view) => {
        view.filterMode.value = 'unowned'
      }
    )
    expect(filtered.filteredCombinations.value.length).toBeGreaterThan(0)
    for (const c of filtered.filteredCombinations.value)
      expect(c.candidates.some((o) => o.charId === last.charId)).toBe(true)
  })

  it('同一组候选只显示一次，保留所有标签选法，保底相同但候选不同的组合分别列出', async () => {
    const { instance } = await renderCalc({
      initialTags: ['高级资深干员', '近战位', '输出', '生存']
    })
    const six = instance.comboGroups.value.filter((tier) => tier.stars === 6)
    expect(six.length).toBeLessThan(7)
    expect(six.length).toBeGreaterThan(1)
    const choices = six.flatMap((row) => row.choices)
    expect(new Set(choices.map((row) => row.key)).size).toBe(7)
    for (const pool of six) {
      for (const choice of pool.choices) {
        expect(choice.candidates).toEqual(pool.candidates)
        expect(choice.sureLock).toBe(pool.choices[0].sureLock)
        expect(choice.mode).toBe(pool.choices[0].mode)
      }
    }
  })

  it('向页面同步手动编辑、公招位和清空后的标签，首次载入不回写', async () => {
    const changes = []
    const { instance } = await renderCalc({
      initialTags: ['治疗'],
      'onUpdate:tags': (tags) => changes.push(tags)
    })
    expect(changes).toEqual([])
    instance.toggleTag('生存')
    instance.toggleTag('治疗')
    instance.applyTags([{ tag: '近战位' }, '输出', '输出'])
    instance.clearTags()
    expect(changes).toEqual([['治疗', '生存'], ['生存'], ['近战位', '输出'], []])
  })

  it('筛选四星及以上和支援机械，未载入标签时从空选择开始', async () => {
    const { html: lockHtml, instance } = await renderCalc(
      { initialTags: ['近战位', '爆发', '特种干员'] },
      (calc) => {
        calc.filterMode.value = 'lock'
      }
    )
    // 爆发+特种干员锁定 1★ THRM-EX（03:50），单选爆发或特种干员为 4★ 保底（09:00），常规近战位 3★ 被过滤
    expect(lockHtml).toContain('THRM-EX')
    expect(instance.filteredCombinations.value.some((c) => c.durationMinutes === 230)).toBe(true)
    expect(
      instance.filteredCombinations.value.every(
        (c) => c.guaranteedStars >= 4 || c.guaranteedStars === 1
      )
    ).toBe(true)

    const { html: emptyHtml, instance: emptyCalc } = await renderCalc({})
    expect(emptyCalc.selectedTags.value).toEqual([])
    expect(emptyHtml).toContain('选择标签后可查看对应的干员')
  })
  it('最多选择五个标签，取消号位和手选其他标签都会解除关联', async () => {
    const tags = ['高级资深干员', '资深干员', '近战位', '输出', '生存']
    const { instance: v } = await renderCalc({
      slots: [{ key: 's', slot: 3, tags, editable: true }]
    })
    const slot = v.slotImports.value[2]
    v.importSlot(slot)
    v.toggleTag('治疗')
    expect(v.selectedTags.value).toEqual(tags)
    v.importSlot(slot)
    expect(v.selectedTags.value).toEqual([])
    v.importSlot(slot)
    v.toggleTag('生存')
    expect(v.source.value.key).toBe('s')
    v.toggleTag('治疗')
    expect(v.source.value).toBeUndefined()
  })
  it('带回当前选法，不向其他号位或已变更的标签组发送选择', async () => {
    const tags = ['高级资深干员', '近战位', '输出', '生存']
    const received = []
    const props = {
      initialTags: tags,
      initialKey: 's',
      slots: [{ key: 's', slot: 3, tags, editable: true }],
      onCarry: (d) => received.push(d)
    }
    const { instance: v } = await renderCalc(props)
    const group = v.comboGroups.value.find((g) => g.choices.length > 1)
    v.swap(group)
    v.carry(group)
    expect(received).toEqual([
      expect.objectContaining({ slot: 3, key: 's', tags: group.choices[1].tags, minutes: 540 })
    ])
    const stale = await renderCalc({ ...props, initialKey: 'previous' })
    expect(stale.html).not.toContain('class="carry"')
    stale.instance.carry(group)
    expect(received).toHaveLength(1)
  })
  it('按干员反查时区分已选标签和全部标签，未知持有情况不标为未持有', async () => {
    const { instance: v } = await renderCalc({ initialTags: ['输出'] })
    const op = v.pool.value.find((o) => o.name === '火神')
    expect(v.missing.value).toEqual([])
    v.pick(op, true)
    expect(v.unit.value.name).toBe('火神')
    expect(v.filteredCombinations.value.map((c) => c.tags)).toEqual([['输出']])
    v.setScope(false)
    expect(v.filteredCombinations.value.length).toBeGreaterThan(1)
    expect(
      v.filteredCombinations.value.every((c) => c.candidates.some((o) => o.name === '火神'))
    ).toBe(true)
  })
  it('稀有标签优先，潜能只在同一星级内排序，未知潜能排在最后', () => {
    expect(tagGroups.find((g) => g.key === 'profession').tags[0].tag).toBe('特种干员')
    const people = [
      { stars: 5, potential: 1 },
      { stars: 4, potential: null },
      { stars: 4, potential: 5 },
      { stars: 4, potential: 2 }
    ]
    expect(byRarity(people, 1)[0].people.map((o) => o.potential)).toEqual([2, 5, null])
    expect(byRarity(people, 2)[0].people.map((o) => o.potential)).toEqual([5, 2, null])
  })
})
