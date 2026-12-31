import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { evaluateRecruitmentBase } from './baseStaffing'
import { efficiencyFacts, officeMetrics, officePages } from './officeDetails'
import { dominantHue } from './officePortrait'
import RecruitBaseStaffing from './RecruitBaseStaffing.vue'

const clean = (html) => html.replace(/ data-v-\w+/g, '')

const render = async (props = {}) =>
  clean(await renderToString(createSSRApp({ render: () => h(RecruitBaseStaffing, props) })))

const personOf = (html, name) =>
  Array.from(html.matchAll(/<img [^>]*>/g), (match) => match[0]).find((item) =>
    item.includes(`alt="${name}"`)
  ) ?? ''

function sampleBase() {
  return {
    generated_at: 1793102400,
    source: 'live',
    observed_at: 1793102340,
    progression_available: true,
    office_level: 3,
    dorm_levels: [5, 5, 5, 5],
    office_plan: { primaries: ['艾雅法拉'], replacements: ['梓兰'] },
    rooms: [
      {
        room: 'contact',
        room_type: 'office',
        label: '人力办公室',
        level: 3,
        operators: [{ name: '梓兰', mood: 20.8, phase: 1, level: 55 }]
      },
      {
        room: 'central',
        room_type: 'control',
        label: '控制中枢',
        level: 5,
        operators: [
          { name: '八幡海铃', mood: 21.4, phase: 2, level: 60 },
          { name: '玛恩纳', mood: 22.1, phase: 2, level: 90 },
          { name: '阿米娅', mood: 23.0, phase: 2, level: 80 }
        ]
      },
      {
        room: 'dormitory_1',
        room_type: 'dormitory',
        label: '1 号宿舍',
        level: 5,
        operators: [{ name: '艾雅法拉', mood: 15.2, phase: 2, level: 90 }]
      }
    ],
    expedited_permit: {
      name: '加急许可',
      item_id: '7002',
      count: 28,
      observed_at: 1793102000,
      source: 'warehouse'
    }
  }
}

function linkedBase(silverAshMood) {
  return {
    source: 'live',
    progression_available: true,
    rooms: [
      {
        room: 'contact',
        room_type: 'office',
        label: '人力办公室',
        operators: [{ name: '圣聆初雪', mood: 20, phase: 2, level: 60 }]
      },
      {
        room: 'central',
        room_type: 'control',
        label: '控制中枢',
        level: 5,
        operators: [{ name: '凛御银灰', mood: silverAshMood, phase: 2, level: 60 }]
      }
    ]
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  delete globalThis.window
})

describe('人力办公室', () => {
  it('首次读取时保留标题和排班入口，暂不显示联络状态', async () => {
    const html = await render({ loading: true })
    expect(html).toContain('排班编辑器')
    expect(html).toContain('正在读取人力办公室')
    expect(html).not.toContain('contact-clock')
    expect(html).not.toContain('无人进驻')
  })

  it('在岗干员和联络进度在上方，心情恢复排在减免前面', async () => {
    const html = await render({
      base: sampleBase(),
      office: {
        latest: { available: 2, capacity: 3, progress_percent: 64, observed_at: 1793102340 }
      },
      canRefresh: true
    })
    expect(html).toContain('人力办公室</h2>')
    expect(html).toContain('实时在岗')
    expect(html).toContain('排班编辑器')
    expect(html).toContain('<strong>2</strong><small>/3</small>')
    expect(html).toContain('data-permit="refresh"')
    expect(html).toContain('width:64%')
    expect(html).toContain('联络进度 64%')
    expect(html).toContain('<strong class="operator-name">梓兰</strong>')
    const captions = [...html.matchAll(/<span class="oi-caption">([^<]+)<\/span>/g)].map(
      (m) => m[1]
    )
    expect(captions).toEqual(['联络效率', '心情恢复中', '心情消耗减免'])
    const rows = Array.from(html.matchAll(/<button [^>]*class="oi-line"[^>]*>/g), (m) => m[0])
    expect(rows).toHaveLength(3)
    for (const row of rows) {
      expect(row).toContain('aria-expanded="false"')
      expect(row).not.toContain('data-tip')
    }
    expect(html).toContain('<strong>155</strong><small>%</small>')
    expect(html).toContain('心情 20.8 / 24，查看联络效率')
    expect(personOf(html, '梓兰')).toContain('/avatar/')
    expect(rows[0]).toContain('7小时45分')
    expect(rows[0]).toContain('梓兰，精一 Lv.55')
    expect(rows[0]).toContain('心理学')
    expect(rows[0]).toContain('八幡海铃')
    expect(rows[0]).toContain('控制中枢')
    expect(rows[2]).toContain('公事公办')
    expect(html).toMatch(/<strong>−0\.\d\d<\/strong><small>\/h<\/small>/)
    expect(html.match(/alt="玛恩纳"/g)).toHaveLength(1)
    expect(rows[1]).toContain('艾雅法拉，办公室主力干员，1 号宿舍，心情 15.2 / 24')
    expect(html).toContain('<strong>15.2</strong><small>/ 24</small>')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('联络中可切换预计完成时间和剩余时间，到时估算可用次数并开始下一轮联络', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(1793102400000)
    const latest = {
      available: 1,
      capacity: 3,
      next_refresh_at: Math.floor(Date.now() / 1000) + 7140
    }
    const props = { base: sampleBase(), office: { latest } }
    const html = await render(props)
    expect(html).toContain('联络中')
    expect(html).toContain('预计完成')
    expect(html).toContain('01:59:00')
    const stale = await render({
      ...props,
      office: { latest: { ...latest, next_refresh_at: Date.now() / 1000 - 60 } }
    })
    expect(stale).toContain('预计联络次数')
    expect(stale).toContain('联络中')
    expect(stale).toContain('<strong>2</strong><small>/3</small>')
  })

  it('次数达到上限时填满进度，隐藏倒计时并说明暂停联络', async () => {
    const html = await render({
      base: sampleBase(),
      office: { latest: { available: 3, capacity: 3 } }
    })
    expect(html).toContain('<strong>3</strong><small>/3</small>')
    expect(html).toContain('width:100%')
    expect(html).toContain('已达上限')
    expect(html).not.toContain('联络中')
    expect(html).toContain('办公室干员暂时不消耗心情')
  })

  it('未生效的联动和注意力涣散的驻员在加成列表中置灰', async () => {
    const html = await render({ base: linkedBase(16) })
    const linked = personOf(html, '凛御银灰')
    expect(linked).not.toContain('is-inactive')
    expect(html).toContain('雪境归心联动')
    expect(personOf(await render({ base: linkedBase(0) }), '凛御银灰')).toContain('is-inactive')
    const tired = sampleBase()
    tired.rooms[0].operators[0].mood = 0
    const inactive = await render({ base: tired })
    const distracted = personOf(inactive, '梓兰')
    expect(distracted).toContain('is-inactive')
    expect(inactive).toContain('注意力涣散 · 技能失效')
  })

  it('办公室空置时不再填色，不显示心情减免', async () => {
    const base = sampleBase()
    base.rooms[0].operators = []
    const html = await render({
      base,
      office: {
        latest: { available: 1, capacity: 3, progress_percent: 30, remaining_seconds: 3600 }
      }
    })
    expect(html).toContain('width:0%')
    expect(html).toContain('办公室空置')
    expect(html).toContain('无人进驻')
    expect(html).toContain('<strong>—</strong>')
    expect(html).not.toContain('<small>%</small>')
    expect(html).not.toContain('心情消耗减免')
  })

  it('无进驻记录时保留排班编辑器查询参数', async () => {
    globalThis.window = {
      location: new URL('http://localhost/record/recruitment?token=test-token&instance_name=main')
    }
    const html = await render()
    expect(html).toContain('暂无进驻记录')
    expect(html).toContain('<strong>—</strong><small>/3</small>')
    expect(html).toContain('未读取')
    expect(html).toContain('Mower 检查人力办公室或公招位后会更新刷新次数')
    expect(html).not.toContain('联络效率')
    expect(html).toContain('href="/plan?token=test-token&amp;instance_name=main"')
    expect(html).not.toMatch(/undefined|NaN/)
  })
})

describe('人力办公室明细', () => {
  it('空闲中的办公室干员单列，保留宿舍、在岗和减免信息', async () => {
    const base = sampleBase()
    base.office_plan.replacements.push('桑葚', '乌有', '月禾', '阿米娅')
    base.idle_office_operators = [
      { name: '桑葚', mood: 18.5 },
      { name: '艾雅法拉' },
      { name: '梓兰' },
      { name: '阿米娅' },
      { name: '桑葚', mood: 18.5 },
      { name: '伊内丝' }
    ]
    const state = evaluateRecruitmentBase(base)
    const metrics = officeMetrics(state)
    expect(metrics.map((metric) => metric.label)).toEqual([
      '联络效率',
      '心情恢复中',
      '空闲中',
      '心情消耗减免'
    ])
    expect(metrics[2]).toMatchObject({
      value: '18.5',
      unit: '/ 24',
      people: [{ name: '桑葚', roleLabel: '办公室替班干员' }]
    })
    expect(state.totalEfficiencyPercent).toBe(155)
    base.idle_office_operators.push({ name: '乌有' }, { name: '月禾' })
    const html = await render({ base })
    expect(html).toContain('空闲中')
    expect(html).toContain('<strong>3</strong><small>人</small>')
    const pages = officePages(officeMetrics(evaluateRecruitmentBase(base)))
    expect(pages.map((page) => page.index)).toEqual([0, 1, 2, 2, 3])
    expect(pages[3].people[0]).toMatchObject({ name: '月禾', mood: { known: false } })
    expect(evaluateRecruitmentBase({ ...base, source: 'plan' }).idleOperators).toEqual([])
  })

  it('单独列出中枢效率加成，减免包含全员贡献且头像不重复', () => {
    const state = evaluateRecruitmentBase(sampleBase())
    const [speed, rest, save] = officeMetrics(state)
    expect(efficiencyFacts(state).map((f) => [f.label, f.value])).toEqual([
      ['基础效率', 100],
      ['非涣散加成', 5],
      ['后勤加成', 40],
      ['中枢加成', 10]
    ])
    expect(speed.value).toBe(155)
    expect(rest.value).toBe('15.2')
    expect(save.helper.name).toBe('玛恩纳')
    expect(save.people.map((op) => op.name)).toEqual(['玛恩纳', '八幡海铃', '阿米娅'])
    expect(save.value).toBe('−' + (save.helper.value + 0.15).toFixed(2))
  })

  it('联动只计一次，缺少恢复数据时保留实际的概览行号', () => {
    const state = evaluateRecruitmentBase(linkedBase(16))
    expect(efficiencyFacts(state).reduce((sum, f) => sum + f.value, 0)).toBe(
      state.totalEfficiencyPercent
    )
    expect(officePages(officeMetrics(state)).map((p) => [p.index, p.metric.key])).toEqual([
      [0, 'speed'],
      [1, 'save']
    ])
  })

  it('宿舍干员分屏显示，概览只占一行，心情未记录时保留占位', () => {
    const base = sampleBase()
    base.office_plan.replacements.push('桑葚', '乌有')
    base.rooms[2].operators.push({ name: '桑葚', mood: 21 }, { name: '乌有', mood: null })
    const metrics = officeMetrics(evaluateRecruitmentBase(base))
    expect(metrics[1].value).toBe(3)
    const pages = officePages(metrics)
    expect(pages.map((p) => p.index)).toEqual([0, 1, 1, 2])
    expect(pages[1].people.map((op) => op.name)).toEqual(['艾雅法拉', '桑葚'])
    expect(pages[2].people[0].name).toBe('乌有')
    expect(pages[2].people[0].mood.known).toBe(false)
  })

  it('头像取色忽略透明及灰色像素，无主色时回退', () => {
    const pixels = [255, 0, 0, 0, 150, 150, 150, 255, 0, 0, 0, 255]
    expect(dominantHue(pixels)).toBe('#a188d8')
    expect(dominantHue([...pixels, 0, 0, 255, 255])).toBe('hsl(240 74% 59%)')
  })
})
