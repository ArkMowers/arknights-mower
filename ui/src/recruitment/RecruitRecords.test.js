import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it, vi } from 'vitest'
import RecruitRecords from './RecruitRecords.vue'
import { recordItems, recordPages, recordVisits, tagDiscovery } from './recordTimeline'
import { emptyOverview } from './overview'

const NAMES = ['炎熔', '阿米娅', '克洛丝', '玫兰莎']

function event(id, overrides = {}) {
  return {
    id,
    kind: 'result_observed',
    slot: 1,
    occurred_at: 1793100000 + id * 60,
    link_status: 'unpaired',
    payload: {},
    ...overrides
  }
}

function recentEvents() {
  const kinds = [
    'tags_observed',
    'result_observed',
    'refresh_confirmed',
    'start_confirmed',
    'decision'
  ]
  const rows = []
  for (let index = 0; index < 50; index += 1) {
    const id = 1050 - index
    const kind = kinds[index % kinds.length]
    const payload =
      kind === 'tags_observed'
        ? { tags: [{ tag: '高级资深干员' }, { tag: '输出' }] }
        : kind === 'result_observed'
          ? { name: NAMES[index % NAMES.length], stars: 3 }
          : kind === 'decision'
            ? { reason: 'manual_rare_tag', expected_star: 6 }
            : {}
    rows.push(
      event(id, {
        kind,
        payload,
        slot: ((id - 1) % 4) + 1,
        occurred_at: 1793244453 - index * 3 * 3600,
        link_status: index === 0 ? 'recovered_unverified' : 'unpaired'
      })
    )
  }
  const noise = ['available', 'recruiting', 'completed'].map((state, index) =>
    event(1060 - index, {
      kind: 'slot_observed',
      slot: 4,
      payload: { state },
      occurred_at: 1793244453 + (3 - index) * 60
    })
  )
  return [...noise, ...rows]
}

function sampleProperties(overrides = {}) {
  return {
    overview: { ...emptyOverview(), generated_at: 1793244453, recent_events: recentEvents() },
    loading: false,
    ...overrides
  }
}

function olderPage() {
  return {
    events: Array.from({ length: 48 }, (_, index) =>
      event(1000 - index, {
        kind: 'tags_observed',
        slot: (index % 4) + 1,
        payload: { tags: [{ tag: '高级资深干员' }] }
      })
    ),
    next_cursor: 952,
    has_more: true
  }
}

async function renderRecords({ properties = sampleProperties(), before, client } = {}) {
  const axiosClient = client || { get: vi.fn().mockResolvedValue({ data: olderPage() }) }
  let instance
  const app = createSSRApp(
    {
      ...RecruitRecords,
      async setup(props, context) {
        instance = RecruitRecords.setup(props, context)
        if (before) await before(instance)
        return instance
      }
    },
    properties
  )
  app.provide('axios', axiosClient)
  const html = await renderToString(app)
  return { html, instance, client: axiosClient }
}

describe('招募记录', () => {
  it('按轮次标记时间，跨分钟保留同一分支，同一分钟的另一轮单独列出', () => {
    const rows = [
      event(1, { run_id: 'first', kind: 'slot_observed' }),
      event(2, { run_id: 'first', kind: 'rush_confirmed', occurred_at: 1793100123 }),
      event(3, { run_id: 'first', payload: { name: '砾', stars: 4 }, occurred_at: 1793100124 }),
      event(4, { run_id: 'first', slot: 2, kind: 'refresh_confirmed', occurred_at: 1793100125 }),
      event(5, { run_id: 'second', payload: { name: '白雪', stars: 4 }, occurred_at: 1793100126 })
    ]
    const visits = recordVisits(recordItems(rows, 'important'), 2, 'important')
    expect(visits.map((v) => v.key)).toEqual(['run:second', 'run:first'])
    expect(visits[1].start).toBe(rows[0].occurred_at)
    const times = recordPages(visits, false)
    expect(times[1].groups.map((group) => group.key)).toEqual([1, 2])
    expect(times[1].groups[0].entries.map((e) => e.row.id)).toEqual([2, 3])
    const slots = recordPages(visits, true)
    expect(slots).toHaveLength(4)
    expect(slots[0].groups.map((group) => group.key)).toEqual(['run:second', 'run:first'])
    expect(slots[2].groups).toHaveLength(0)
    const results = recordVisits(recordItems(rows, 'results'), 20, 'results')
    expect(results.map((v) => v.time)).toEqual(visits.map((v) => v.time))
  })

  it('刷新只关联同轮同位的确认与新标签，标签组合下方仍列出五项', async () => {
    const tags = ['近卫干员', '狙击干员', '医疗干员', '防护', '近战位']
    const rows = [
      event(1, { kind: 'refresh_requested', run_id: 'a', event_id: 'r' }),
      event(2, {
        kind: 'refresh_confirmed',
        run_id: 'a',
        event_id: 'c',
        link_status: 'same_run',
        payload: { request_event_id: 'r' }
      }),
      event(3, {
        kind: 'tags_observed',
        run_id: 'a',
        tag_group_id: 'g',
        payload: { refresh_event_id: 'c', source: 'after_refresh', tags }
      }),
      event(4, { kind: 'rush_confirmed', run_id: 'a' })
    ]
    const { html } = await renderRecords({
      properties: sampleProperties({ overview: { recent_events: rows } })
    })
    expect(html).toContain('发现五星标签组合')
    expect(html).toContain('data-icon="refresh"')
    expect(html).toContain('data-icon="rush"')
    const group = html.split('aria-label="本次识别的全部标签">')[1].split('</div>')[0]
    expect([...group.matchAll(/<span>([^<]+)<\/span>/g)].map((match) => match[1])).toEqual(tags)
    expect(recordItems(rows, 'refresh').map((e) => e.tags)).toEqual([tags])
    expect(recordItems(rows, 'tags').map((e) => e.icon)).toEqual(['refresh'])
    expect(recordItems(rows, 'all')).toHaveLength(4)
    for (const mismatch of [
      { slot: 2 },
      { run_id: 'b' },
      { payload: { tags, source: 'after_refresh' } }
    ]) {
      expect(recordItems([rows[1], { ...rows[2], ...mismatch }], 'refresh')[0].tags).toEqual([])
    }
  })

  it('按实际可得星级区分单标签与组合，优先采用历史计算结果', () => {
    const top = tagDiscovery(['高级资深干员', '资深干员', '输出', '近战位', '生存'])
    expect(top.title).toBe('发现六星标签')
    expect(top.examples.map((e) => e.tags)).toEqual([['高级资深干员']])
    expect(top.solo.get('资深干员')).toBe(5)
    expect(tagDiscovery(['快速复活']).title).toBe('发现四星及以上标签')
    expect(tagDiscovery(['近卫干员', '防护']).solo.size).toBe(0)
    expect(
      tagDiscovery(['近卫干员', '防护'], [{ tags: ['近卫干员', '防护'], stars: 3 }])
    ).toBeNull()
    expect(tagDiscovery(['快速复活', '控场', '位移', '削弱']).examples.length).toBeLessThanOrEqual(
      2
    )
  })
  it('旧记录缺少轮次时按分钟分组，每个公招位一个分支，保留各条事件', async () => {
    const rows = [
      'result_observed',
      'start_confirmed',
      'refresh_confirmed',
      'start_confirmed',
      'refresh_confirmed'
    ].map((kind, i) =>
      event(5 - i, {
        kind,
        slot: i === 2 ? 2 : 1,
        occurred_at: 1793100000 + (i === 4 ? -1 : 5 - i),
        payload: { name: '砾', stars: 4 }
      })
    )
    const { html } = await renderRecords({
      properties: sampleProperties({ overview: { ...emptyOverview(), recent_events: rows } })
    })
    expect(html.match(/<article /g)).toHaveLength(2)
    expect(html.match(/class="rh-group"/g)).toHaveLength(3)
    expect(html.match(/class="rh-step\b/g)).toHaveLength(5)
  })

  it('默认展示最近三天的重要事件，招募结果带干员头像，可继续加载', async () => {
    const { html } = await renderRecords()
    expect(html).toContain('aria-label="记录时间"')
    const filters = html.split('aria-label="按记录类型筛选"')[1].split('</div>')[0]
    expect(filters.match(/<button /g)).toHaveLength(6)
    expect(filters).toMatch(/aria-pressed="true"[^>]*>\s*重点/)
    expect(filters).not.toContain('巡检')
    expect(filters).not.toContain('手动选择')
    expect(filters).toContain('开始招募')
    expect(filters).toContain('获得干员')
    expect(html).toContain('获得「炎熔」')
    expect(html).toContain('aria-label="3星"')
    expect(html).not.toContain('3★ 干员')
    expect(html).toContain('/avatar/%E7%82%8E%E7%86%94.webp')
    expect(html).toContain('发现六星标签')
    expect(html).toContain('刷新标签')
    expect(html).toContain('开始招募')
    expect(html).toContain('回放 Mower 的操作')
    expect(html).not.toContain('rh-replaying')
    expect(html).toContain('已保留「高级资深干员」标签')
    expect(html).not.toContain('无法确定是哪次招募')
    expect(html).not.toContain('未关联到开始记录')
    expect(html).not.toContain('公招位空闲')
    expect(html).toContain('已显示 25 / 50 条')
    expect(html).toContain('加载更早的记录')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('全部记录折叠连续同状态，结果可单独筛选，空筛选可回退', async () => {
    const raw = await renderRecords({
      before: (instance) => instance.selectFilter('all'),
      properties: sampleProperties({
        overview: {
          ...emptyOverview(),
          generated_at: 1793244453,
          recent_events: [
            event(5, {
              kind: 'slot_observed',
              slot: 2,
              payload: { state: 'available' },
              occurred_at: 1793100600
            }),
            event(4, {
              kind: 'slot_observed',
              slot: 2,
              payload: { state: 'available' },
              occurred_at: 1793100540
            }),
            event(3, {
              kind: 'slot_observed',
              slot: 2,
              payload: { state: 'available' },
              occurred_at: 1793100480
            }),
            event(2, {
              kind: 'result_observed',
              slot: 2,
              payload: { name: '炎熔', stars: 3 },
              occurred_at: 1793100420
            })
          ]
        }
      })
    })
    expect(raw.html).toMatch(/×\s*3/)
    expect(raw.html.match(/<strong[^>]*>\s*公招位空闲/g)).toHaveLength(1)
    expect(raw.html).toContain('获得「炎熔」')

    const resultsOnly = await renderRecords({
      before: (instance) => instance.selectFilter('results')
    })
    expect(resultsOnly.html).toContain('获得「炎熔」')
    expect(resultsOnly.html).not.toContain('识别标签')
    expect(resultsOnly.html).not.toContain('rh-discovery')
    expect(resultsOnly.html).not.toContain('records__pending')

    const emptyFilter = await renderRecords({
      before: (instance) => instance.selectFilter('starts'),
      properties: sampleProperties({
        overview: {
          ...emptyOverview(),
          generated_at: 1793244453,
          recent_events: [
            event(1, { kind: 'result_observed', payload: { name: '炎熔', stars: 3 } })
          ]
        }
      })
    })
    expect(emptyFilter.html).toContain('没有符合条件的记录')
    expect(emptyFilter.html).toContain('查看全部')
  })

  it('按北京时间倒序分组，id 与发生时间不一致时同一天不重复分组', async () => {
    const dayRows = [
      event(5, {
        kind: 'result_observed',
        payload: { name: '阿米娅', stars: 4 },
        occurred_at: 1793244453
      }),
      event(4, {
        kind: 'result_observed',
        payload: { name: '克洛丝', stars: 3 },
        occurred_at: 1793158053
      }),
      event(3, {
        kind: 'result_observed',
        payload: { name: '玫兰莎', stars: 3 },
        occurred_at: 1793240000
      }),
      event(2, {
        kind: 'result_observed',
        payload: { name: '炎熔', stars: 3 },
        occurred_at: 1793071653
      })
    ]
    const { html } = await renderRecords({
      properties: sampleProperties({
        overview: { ...emptyOverview(), generated_at: 1793244453, recent_events: dayRows }
      })
    })
    expect(html.indexOf('获得「阿米娅」')).toBeLessThan(html.indexOf('获得「玫兰莎」'))
    expect(html.indexOf('获得「玫兰莎」')).toBeLessThan(html.indexOf('获得「克洛丝」'))
    expect(html.indexOf('获得「克洛丝」')).toBeLessThan(html.indexOf('获得「炎熔」'))
    const days = [...html.matchAll(/class="rh-date">([^<]+)</g)].map((m) => m[1])
    expect(days).toHaveLength(3)
    expect(new Set(days).size).toBe(days.length)
  })

  it('总览记录不足三天时仅补读一页，限制首屏条数并保留更早记录', async () => {
    const now = 1793244453
    const rows = Array.from({ length: 150 }, (_, i) =>
      event(150 - i, { occurred_at: now - i * 600, payload: { name: '炎熔' } })
    )
    const client = {
      get: vi
        .fn()
        .mockResolvedValue({ data: { events: rows.slice(50).reverse(), has_more: false } })
    }
    const { html } = await renderRecords({
      properties: sampleProperties({
        overview: { generated_at: now, recent_events: rows.slice(0, 50) }
      }),
      client,
      before: async (instance) => {
        await instance.fillRecent()
        await instance.fillRecent()
      }
    })
    expect(client.get).toHaveBeenCalledTimes(1)
    expect(client.get).toHaveBeenCalledWith(expect.stringContaining('/recruitment/events'), {
      params: { before_id: 101, limit: 200 },
      timeout: 15000
    })
    expect(html).toContain('已显示 80 / 150 条')
    expect(html).toContain('加载更早的记录')
  })

  it('加载更早的记录先展开本地缓存再请求翻页，请求失败时保留已有记录并提供重试', async () => {
    const client = { get: vi.fn().mockResolvedValue({ data: olderPage() }) }
    let loaded
    const { html } = await renderRecords({
      client,
      before: async (instance) => {
        await instance.fillRecent()
        await instance.loadMore()
        expect(client.get).not.toHaveBeenCalled()
        await instance.loadMore()
        loaded = instance
      }
    })
    expect(client.get).toHaveBeenCalledTimes(1)
    expect(client.get).toHaveBeenCalledWith(expect.stringContaining('/recruitment/events'), {
      params: { before_id: 1001, limit: 200 },
      timeout: 15000
    })
    expect(loaded.allEvents.value).toHaveLength(53 + 48)
    expect(html).toContain('已显示 80 / 98 条')

    const failedClient = { get: vi.fn().mockRejectedValue(new Error('offline')) }
    const failed = await renderRecords({
      client: failedClient,
      before: async (instance) => {
        await instance.loadMore()
        await instance.loadMore()
      }
    })
    expect(failed.html).toContain('读取招募记录失败')
    expect(failed.html).toContain('重试')
    expect(failed.html).toContain('获得「炎熔」')
  })

  it('记录页只展示历史，不重复主页的标签选择操作', async () => {
    const { html } = await renderRecords({ properties: sampleProperties() })
    expect(html).not.toContain('records__pending')
    expect(html).not.toContain('手动招募')
    expect(html).not.toContain('queue__go')
    expect(html).toContain('等待手动选择标签')
    expect(html).toContain('手动选择')
    expect(html).not.toContain('统计账号')
    expect(html).not.toContain('记录说明')
  })

  it('跨巡检识别标签不会提示结果关联异常，只有未能关联的获得记录显示提示', async () => {
    const tag = {
      kind: 'tags_observed',
      tag_group_id: 'group-a',
      link_status: 'recovered_unverified',
      payload: { tags: ['输出', '生存'], source: 'after_refresh' }
    }
    const rows = [
      event(6, tag),
      event(5, { ...tag, slot: 2, tag_group_id: 'group-b' }),
      event(4, { ...tag, link_status: 'same_run' }),
      event(3, {
        kind: 'result_observed',
        payload: { name: '砾', stars: 4 },
        link_status: 'recovered_unverified'
      }),
      event(2, {
        kind: 'slot_observed',
        payload: { state: 'available' },
        link_status: 'recovered_unverified'
      }),
      event(1, {
        kind: 'result_reobserved',
        payload: { name: '砾' },
        link_status: 'recovered_unverified'
      })
    ]
    const properties = sampleProperties({ overview: { recent_events: rows } })
    const tags = await renderRecords({ properties, before: (r) => r.selectFilter('tags') })
    expect(tags.instance.displayItems.value.map((item) => item.row.id)).toEqual([6, 5])
    expect(tags.html).toContain('识别 2 次')
    expect(tags.html).not.toContain('未关联到开始记录')
    const all = await renderRecords({ properties, before: (r) => r.selectFilter('all') })
    expect(all.instance.displayItems.value).toHaveLength(rows.length)
    expect(all.html.match(/未关联到开始记录/g)).toHaveLength(1)
    expect(all.html).toContain('重复识别，不计入获得次数')
    const focus = await renderRecords({
      properties: { ...properties, focus: { kind: 'tags', name: '生存', filters: { slot: 1 } } }
    })
    expect(focus.instance.displayItems.value.map((item) => item.repeat)).toEqual([2])
  })

  it('首次加载展示骨架屏，无记录时展示清晰空态', async () => {
    const skeleton = await renderRecords({
      properties: sampleProperties({
        loading: true,
        overview: { ...emptyOverview(), generated_at: null, recent_events: [] }
      })
    })
    expect(skeleton.html).toContain('rc-skeleton')
    expect(skeleton.html).not.toContain('暂无待处理的公招位')
    expect(skeleton.html).not.toContain('0 个公招位')

    const empty = await renderRecords({
      properties: sampleProperties({
        overview: emptyOverview()
      })
    })
    expect(empty.html).toContain('暂无招募记录')
    expect(empty.html).not.toMatch(/undefined|NaN/)
  })
  it('重点和开始招募合并同一公招位、同一轮招募的请求与确认，全部保留原始步骤', async () => {
    const start = { run_id: 'a', recruitment_id: 'h', link_status: 'same_run' }
    const request = event(61, {
      ...start,
      event_id: 'request',
      link_status: 'unpaired',
      kind: 'start_requested',
      payload: { duration_minutes: 540, selected_tags: ['输出'] }
    })
    const confirm = event(62, {
      ...start,
      kind: 'start_confirmed',
      payload: { request_event_id: 'request' }
    })
    const setup = (last, filter = 'important') =>
      renderRecords({
        properties: sampleProperties({ overview: { recent_events: [request, last] } }),
        before: (view) => view.selectFilter(filter)
      })
    const summary = await setup(confirm)
    expect(summary.instance.displayItems.value).toHaveLength(1)
    expect(summary.html).toContain('开始招募')
    expect(summary.html).toContain('data-icon="start"')
    expect((await setup(confirm, 'starts')).instance.displayItems.value).toHaveLength(1)
    expect(summary.instance.displayItems.value[0]).toMatchObject({
      detail: '9小时',
      tags: ['输出']
    })
    expect(summary.html).toMatch(/data-tip="9小时"[^]*?class="rh-chips"[^]*?输出/)
    for (const props of [
      { slot: 2 },
      { run_id: 'b' },
      { recruitment_id: null },
      { link_status: 'recovered_unverified' },
      { tag_group_id: 'other' },
      { payload: { request_event_id: 'other' } }
    ]) {
      expect((await setup({ ...confirm, ...props })).instance.displayItems.value).toHaveLength(2)
    }
    expect((await setup(confirm, 'all')).instance.displayItems.value).toHaveLength(2)
  })

  it('从干员或标签进入记录时沿用时间和公招位，清除筛选可回到全部记录', async () => {
    const focus = {
      kind: 'results',
      name: '炎熔',
      filters: { slot: 1, start: 100, end: 200 },
      scope: '1 号位'
    }
    const rows = [
      event(1, { occurred_at: 100, payload: { name: '炎熔' } }),
      event(2, { occurred_at: 200, payload: { name: '炎熔' } }),
      event(3, { occurred_at: 101, payload: { name: '炎熔' }, slot: 2 }),
      event(4, { occurred_at: 115, payload: { name: '砾' } }),
      event(5, { occurred_at: 120, kind: 'tags_observed', payload: { tags: [{ tag: '输出' }] } })
    ]
    const props = { overview: { recent_events: rows }, focus }
    const clear = vi.fn()
    const result = await renderRecords({
      properties: sampleProperties({ ...props, 'onUpdate:focus': clear })
    })
    expect(result.instance.displayItems.value.map((e) => e.row.id)).toEqual([1])
    result.instance.selectFilter('all')
    expect(clear).toHaveBeenCalledWith(null)
    const tag = await renderRecords({
      properties: sampleProperties({ ...props, focus: { ...focus, kind: 'tags', name: '输出' } })
    })
    expect(tag.instance.displayItems.value.map((e) => e.row.id)).toEqual([5])
    const empty = await renderRecords({
      properties: sampleProperties({ focus: { ...focus, name: '尚未加载的干员' } })
    })
    expect(empty.html).toContain('没有符合条件的记录')
    expect(empty.html).toContain('加载更早的记录')
    expect(empty.html).toContain('清除筛选')
  })
  it('相关记录请求只读取所选期间、公招位和类型，更早记录不会污染未筛选的游标', async () => {
    const focus = {
      kind: 'results',
      name: '炎熔',
      scope: '1 号位',
      filters: { slot: 1, start: 20, end: 40 }
    }
    const { client, instance } = await renderRecords({ properties: sampleProperties({ focus }) })
    const boundary = instance.allEvents.value.at(-1).id
    await instance.loadMore()
    expect(client.get.mock.calls[0][1].params).toEqual({
      kind: 'result_observed',
      start: 20,
      end: 40,
      slot: 1,
      limit: 200,
      before_id: boundary
    })
    expect(instance.events.data.value).toEqual([])
  })
})
