import axios from 'axios'
import { items as sharedItems } from '../../arknights_mower/data/growth_values.json'
import { createPinia } from 'pinia'
import { useGuiStore } from '../src/stores/gui.js'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { NTimePicker } from 'naive-ui'
import { setup as setupSsrStyles } from '@css-render/vue3-ssr'
import {
  createPreviewAdapter,
  createPreviewConfiguration,
  createPreviewData,
  installPreviewBackend,
  previewWebSocket
} from './mock.js'
import { ORDER_PRICES, ORDER_TYPES } from '../src/utils/baseReport.js'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('offline preview', () => {
  it('clears a custom switch time only when leaving the active plan', async () => {
    const client = axios.create({
      adapter: createPreviewAdapter(createPreviewData({ maa_weekly_plan_active: '常规' }))
    })
    const path = '/weekly-plans/active'
    await client.post(path, { active: '活动', plan: [] })
    await client.post('/weekly-plans/activity-fallback', {
      source: '活动',
      target: '常规',
      switch_time: 250
    })
    expect(
      (await client.post(path, { active: '活动' })).data.activity_fallback_switch_times
    ).toEqual({
      活动: 250
    })
    expect((await client.post(path, { active: '常规' })).data).toMatchObject({
      activity_fallbacks: { 活动: '常规' },
      activity_fallback_switch_times: {}
    })
  })

  it('keeps both saved plans when a create-only request repeats a known name', async () => {
    const client = axios.create({
      adapter: createPreviewAdapter(createPreviewData({ maa_weekly_plan_active: '当前方案' }))
    })
    const path = '/weekly-plans/active'
    const saved = [{ weekday: '周一', stage: ['1-7'] }]
    await client.post(path, { active: '活动方案', create_only: true, plan: saved })
    await client.post(path, { active: '当前方案' })

    await expect(
      client.post(path, {
        active: '活动方案',
        create_only: true,
        plan: [],
        source_inventory_config: { enabled: true }
      })
    ).rejects.toMatchObject({
      response: { status: 409, data: { error: 'weekly_plan_already_exists' } }
    })
    expect((await client.get('/weekly-plans')).data).toMatchObject({
      active: '当前方案',
      inventory_config: { enabled: false }
    })
    expect((await client.post(path, { active: '活动方案' })).data.plan).toEqual(saved)
  })

  it('keeps recycling totals and quality counts in the selected date range', async () => {
    const data = createPreviewData({})
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const path = '/report/recycling_history'
    const { data: all } = await client.get(path)
    expect(all.total).toBe(4)
    expect(all.comparison.extra_rate).toBeCloseTo(0.05137464987935782, 10)
    expect(all.comparison.per_material).toBeCloseTo(22.683501358461147, 10)
    expect(all.comparison.qualities).toEqual([
      { rarity: 2, probability: expect.closeTo(0.4091785930442247, 10) },
      { rarity: 3, probability: expect.closeTo(0.46890991717992275, 10) },
      { rarity: 4, probability: expect.closeTo(0.11698597182805576, 10) },
      { rarity: 5, probability: expect.closeTo(0.004925517947796719, 10) }
    ])
    expect(all.qualities.reduce((sum, item) => sum + item.count, 0)).toBe(20)
    const { today } = data.recycling
    const { data: daily } = await client.get(path, { params: { startDate: today, endDate: today } })
    expect(daily.records).toEqual(all.records.slice(0, 1))
    expect(daily.materials).toHaveLength(3)
    expect(daily.qualities).toEqual([
      { rarity: 2, count: 3 },
      { rarity: 3, count: 2 },
      { rarity: 4, count: 1 }
    ])
    expect(daily.comparison.expected_sanity).toBeCloseTo(6 * daily.comparison.per_material)
    expect(daily.comparison.actual_sanity).toBeCloseTo(
      2 * sharedItems['30063'].value + 3 * sharedItems['30012'].value + sharedItems['30034'].value,
      10
    )
    expect(daily.comparison.actual_sanity).toBeLessThan(all.comparison.actual_sanity)
    expect((await client.get(path + '?endDate=2000-01-01')).data.total).toBe(0)
  })

  it('retries one failed collection in memory and keeps the period totals', async () => {
    vi.stubGlobal('location', { search: '?recycling=retry' })
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    const path = '/report/recycling_history'
    const before = (await client.get(path)).data
    const failed = before.records.find((row) => row.upload_status === 'failed')
    const retry = path + '/' + failed.id + '/retry'
    await client.post(retry)
    expect(
      (await client.get(path)).data.records.find((row) => row.id === failed.id).upload_status
    ).toBe('pending')
    const after = (await client.get(path)).data
    expect(after.records.every((row) => row.upload_status === 'submitted')).toBe(true)
    expect(after.materials).toEqual(before.materials)
    await expect(client.post(retry)).rejects.toMatchObject({ response: { status: 409 } })
  })

  it('distinguishes an empty recycling report from a failed read', async () => {
    const read = (mode) => {
      vi.stubGlobal('location', { search: `?recycling=${mode}` })
      const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
      return client.get('/report/recycling_history')
    }
    await expect(read('empty')).resolves.toMatchObject({
      data: { total: 0, records: [], materials: [], qualities: [] }
    })
    await expect(read('error')).rejects.toMatchObject({ response: { status: 503 } })
  })

  it('generates date records and ordinal rewards from the same sign-ins across a missed day', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-11-19T04:00:00Z'))
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    const { data: history } = await client.get('/skland/statistics', {
      params: { startDate: '2026-11-01', endDate: '2026-11-19' }
    })
    const { data: current } = await client.post('/skland/rewards/refresh', {})
    const { data: october } = await client.get('/skland/rewards', { params: { month: '2026-10' } })
    const first = current.pairs.find((pair) => pair.role_key === 'preview-role-1')
    const external = current.pairs.find((pair) => pair.role_key === 'preview-role-2')
    expect(first.reward_slots).toHaveLength(30)
    expect(first.signed_dates).not.toContain('2026-11-12')
    expect(first.signed_dates.at(-1)).toBe('2026-11-19')
    expect(first.signed_dates).toHaveLength(18)
    expect(october.pairs[0].reward_slots).toHaveLength(31)
    expect(external).not.toHaveProperty('signed_dates')
    expect(external.reward_slots.filter((slot) => slot.done)).toHaveLength(19)
    expect(
      history.records.some((row) => row.role_key === external.role_key && row.date === '2026-11-17')
    ).toBe(false)
    for (const { date, role_key, item, count } of history.records.filter(
      (row) => row.outcome === 'signed'
    )) {
      const role = current.pairs.find((pair) => pair.role_key === role_key)
      const ordinal = role.signed_dates
        ? role.signed_dates.indexOf(date)
        : Number(date.slice(-2)) - 1
      expect(role.reward_slots[ordinal]).toMatchObject({ done: true, rewards: [{ item, count }] })
    }
  })

  it('supplies a single task forecast and readable refresh target without inferring group shifts', () => {
    const data = createPreviewData({})
    const forecast = data.logs.find((entry) => entry.task)
    expect(forecast.task).toMatchObject({
      title: '安排干员',
      rooms: [{ id: 'room_2_1', label: '贸易站 B201', agents: ['Current', '但书', '龙舌兰'] }],
      backups: []
    })
    expect(data.tasks.find((task) => task.meta_data === 'room_2_1').presentation.targets).toEqual([
      { id: 'room_2_1', label: '贸易站 B201' }
    ])
  })
  it('loads the new shop and copilot forms without device or resource access', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    expect((await client.get('/maa-event-shop')).data).toMatchObject({
      shops: [],
      reruns: expect.arrayContaining([expect.objectContaining({ id: 'act56sre' })])
    })
    expect((await client.get('/maa-paradox')).data.scripts).toHaveLength(2)
    expect((await client.get('/maa-copilot')).data.scripts).toHaveLength(2)
    await expect(client.post('/maa-event-shop', {})).rejects.toMatchObject({
      response: { status: 405 }
    })
  })
  it.each(['copilot', 'paradox'])('edits only one configured %s preview row', async (kind) => {
    const client = axios.create({
      adapter: createPreviewAdapter(createPreviewData(createPreviewConfiguration({})))
    })
    const url = '/maa-long-task-status?kind=' + kind
    const { data: queue } = await client.get(url)
    expect(queue.items[0]).toBe('completed')
    const change = { queue_key: queue.queue_key, index: 1, expected: 'pending', completed: true }
    const { data: updated } = await client.patch(url, change)
    expect(updated.items).toEqual(
      queue.items.map((status, index) => (index === 1 ? 'completed' : status))
    )
    await expect(client.patch(url, change)).rejects.toMatchObject({ response: { status: 409 } })
  })

  it.each([false, true])(
    'updates a failed rerun stage and clears its reason (completed=%s)',
    async (completed) => {
      const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
      const url = '/stage/event-rerun'
      const { data } = await client.get(url)
      expect(data.progress['OS-7']).toBe('failed')
      expect(data.failure_reasons['OS-7']).toBeTruthy()
      expect(data.retryable_failures).toContain('OS-7')
      expect(data.progress['OS-8']).toBe('failed')
      expect(data.retryable_failures).not.toContain('OS-8')
      const change = { event_key: data.event.key, stage: 'OS-7', expected: 'failed', completed }
      const saved = (await client.patch(url, change)).data
      expect(saved.progress['OS-7'] || 'pending').toBe(completed ? 'completed' : 'pending')
      expect(saved.failure_reasons).not.toHaveProperty('OS-7')
      expect(saved.retryable_failures).not.toContain('OS-7')
      expect((await client.get(url)).data).toEqual(saved)
    }
  )

  it('keeps depot choices across independent edits and ignores a later migration', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const options = { headers: { 'X-Mower-Config-Generation': 'obsolete' } }
    expect((await client.get('/gui/depot')).data).toEqual({ depot: null })

    const migrated = await client.put(
      '/gui/depot',
      { depot: { favorites: ['龙门币'] }, migrate: true },
      options
    )
    expect(migrated.data.depot).toEqual({
      favorites: ['龙门币'],
      view: {
        stockFilter: 'all',
        deltaFilter: 'all',
        showDerived: true,
        sortMode: 'tier',
        showcaseTab: 'core'
      },
      baseline: {
        mode: 'time',
        preset: 'previous',
        range: null,
        followLatest: true,
        startKey: 'previous',
        endKey: 'latest'
      }
    })
    const view = { ...migrated.data.depot.view, sortMode: 'name', showcaseTab: 'favorites' }
    await client.put('/gui/depot', { depot: { view } }, options)
    const afterRace = await client.put(
      '/gui/depot',
      { depot: { favorites: ['赤金'] }, migrate: true },
      options
    )
    expect(afterRace.data.depot).toEqual({ ...migrated.data.depot, view })
    afterRace.data.depot.favorites.push('赤金')
    expect((await client.get('/gui/depot')).data.depot.favorites).toEqual(['龙门币'])
    expect(data.config).toEqual({ theme: 'light' })
    const freshClient = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    expect((await freshClient.get('/gui/depot')).data).toEqual({ depot: null })
  })

  it.each([
    {},
    { depot: {} },
    { depot: [] },
    { depot: { unknown: true } },
    { depot: { favorites: [] }, migrate: 'yes' }
  ])('rejects malformed depot preference group update %j', async (payload) => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    await expect(client.put('/gui/depot', payload)).rejects.toMatchObject({
      response: { status: 400 }
    })
    expect((await client.get('/gui/depot')).data).toEqual({ depot: null })
  })

  it('previews image selection and reset independently of profile generation', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    const options = { headers: { 'X-Mower-Config-Generation': 'obsolete' } }
    expect((await client.get('/gui/log-background')).status).toBe(204)
    const uploaded = await client.put(
      '/gui/log-background',
      new Blob(['png image'], { type: 'image/png' }),
      options
    )
    expect(uploaded.status).toBe(200)
    expect(uploaded.data.type).toBe('image/webp')
    expect((await client.get('/gui/log-background')).data).toBe(uploaded.data)
    expect((await client.delete('/gui/log-background', options)).status).toBe(204)
    expect((await client.get('/gui/log-background')).status).toBe(204)
  })
  it('serves all waiting scene rows while preserving supplied values and fixture isolation', async () => {
    const initial = { waiting_scene: { LOADING: [4, 20] } }
    const data = createPreviewData(createPreviewConfiguration(initial))
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const { data: config } = await client.get('/conf')
    expect(config.waiting_scene).toEqual({
      CONNECTING: [1, 10],
      UNKNOWN: [1, 10],
      LOADING: [4, 20],
      LOGIN_LOADING: [3, 10],
      LOGIN_MAIN_NOENTRY: [3, 10],
      OPERATOR_ONGOING: [10, 30]
    })
    await client.patch('/conf', { waiting_scene: { LOADING: [5, 15] } })
    expect(initial).toEqual({ waiting_scene: { LOADING: [4, 20] } })
    expect(createPreviewConfiguration({}).waiting_scene.LOADING).toEqual([2, 30])
  })

  it.each([
    [{}, 9, 1],
    [{ recruit_gap: false, recruit_auto_5: 'hand' }, 9, 1],
    [{ recruit_gap: -1, recruit_auto_5: 0 }, 9, 1],
    [{ recruit_gap: Number.POSITIVE_INFINITY, recruit_auto_5: Number.NaN }, 9, 1],
    [{ recruit_gap: null, recruit_auto_5: '2' }, 9, 1],
    [{ recruit_gap: 0, recruit_auto_5: 1 }, 0, 1],
    [{ recruit_gap: 3.5, recruit_auto_5: 2 }, 3.5, 2]
  ])('serves valid recruitment settings for preview input %j', async (settings, gap, autoFive) => {
    const initial = { ...settings, recruit_enable: false, recruit_auto_only5: true }
    const original = structuredClone(initial)
    const client = axios.create({
      adapter: createPreviewAdapter(createPreviewData(createPreviewConfiguration(initial)))
    })
    expect((await client.get('/conf')).data).toMatchObject({
      recruit_gap: gap,
      recruit_auto_5: autoFive,
      recruit_enable: false,
      recruit_auto_only5: true
    })
    expect(initial).toEqual(original)
  })

  it('merges appearance edits independently without changing business configuration', async () => {
    const data = createPreviewData({ theme: 'light' })
    const originalConfig = structuredClone(data.config)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    expect((await client.get('/gui/appearance')).data).toEqual({
      software_version_display: 'version',
      software_version_language: 'en',
      watermark_visible: true,
      task_settings_layout: 'checklist',
      task_settings_favorites: ['device', 'stage-plan', 'long'],
      configuration_layout: 'separate',
      task_navigation_order: { groups: [], entries: [] },
      settings_navigation_order: { groups: [], entries: [] },
      configuration_navigation_width: null,
      base_report_mode: 'standard',
      halloween_mode: 'auto',
      christmas_mode: 'auto',
      task_queue_display: 'portraits',
      running_log_layout: 'right_rail'
    })
    await client.put('/gui/appearance', { task_settings_layout: 'waterfall' })
    const favorites = ['recruit', 'stage-plan']
    await client.put('/gui/appearance', { task_settings_favorites: favorites })
    await client.put('/gui/appearance', { configuration_layout: 'combined' })
    await client.put('/gui/appearance', { task_navigation_order: { entries: ['stage-plan'] } })
    await client.put('/gui/appearance', { configuration_navigation_width: 320 })
    await client.put('/gui/appearance', { software_version_display: 'channel' })
    await client.put('/gui/appearance', { software_version_language: 'zh' })
    const customLayout = 'custom:split:daily,log,tasks|screenshot'
    await expect(
      client.put('/gui/appearance', { running_log_layout: customLayout })
    ).resolves.toMatchObject({
      data: { running_log_layout: customLayout }
    })
    await expect(
      client.put('/gui/appearance', {
        watermark_visible: false,
        watermark_confirmation: '反馈问题时务必说明具体版本'
      })
    ).resolves.toMatchObject({
      data: { watermark_visible: false }
    })
    expect((await client.get('/gui/appearance')).data).toEqual({
      software_version_display: 'channel',
      software_version_language: 'zh',
      watermark_visible: false,
      task_settings_layout: 'waterfall',
      task_settings_favorites: favorites,
      configuration_layout: 'combined',
      task_navigation_order: { groups: [], entries: ['stage-plan'] },
      settings_navigation_order: { groups: [], entries: [] },
      configuration_navigation_width: 320,
      base_report_mode: 'standard',
      halloween_mode: 'auto',
      christmas_mode: 'auto',
      task_queue_display: 'portraits',
      running_log_layout: customLayout
    })
    expect(data.config).toEqual(originalConfig)
    expect(data.appearance).not.toHaveProperty('watermark_confirmation')
    await client.put('/gui/appearance', {
      software_version_display: 'version',
      software_version_language: 'en',
      watermark_visible: true,
      task_settings_layout: 'checklist',
      base_report_mode: 'standard',
      halloween_mode: 'auto',
      christmas_mode: 'auto',
      task_queue_display: 'portraits',
      running_log_layout: 'right_rail'
    })
    expect(data.appearance).toEqual({
      software_version_display: 'version',
      software_version_language: 'en',
      watermark_visible: true,
      task_settings_layout: 'checklist',
      task_settings_favorites: favorites,
      configuration_layout: 'combined',
      task_navigation_order: { groups: [], entries: ['stage-plan'] },
      settings_navigation_order: { groups: [], entries: [] },
      configuration_navigation_width: 320,
      base_report_mode: 'standard',
      halloween_mode: 'auto',
      christmas_mode: 'auto',
      task_queue_display: 'portraits',
      running_log_layout: 'right_rail'
    })
  })

  it.each([
    {},
    { task_settings_layout: 'grid' },
    { task_settings_layout: 'waterfall', software_version_display: 'invalid' },
    { task_settings_layout: 'invalid', software_version_display: 'channel' },
    { software_version_language: 'zh-CN', software_version_display: 'channel' },
    { software_version_language: null },
    { watermark_visible: null },
    { watermark_visible: 0 },
    { watermark_visible: 1 },
    { watermark_visible: 'false' },
    { watermark_visible: [] },
    { watermark_visible: {} },
    { watermark_visible: false },
    { watermark_visible: false, watermark_confirmation: '我知道了' },
    { watermark_visible: false, watermark_confirmation: true },
    { watermark_visible: false, watermark_confirmation: ['反馈问题时务必说明具体版本'] },
    { watermark_confirmation: '反馈问题时务必说明具体版本' },
    { watermark_visible: true, watermark_confirmation: '反馈问题时务必说明具体版本' },
    { software_version_display: 'channel', watermark_visible: false },
    { software_version_display: 'channel', watermark_visible: 'true' },
    { task_settings_layout: 'waterfall', unknown: true },
    { task_settings_layout: 'waterfall', constructor: 'channel' },
    { unknown_navigation_order: {} },
    { settings_navigation_order: { groups: null } },
    { base_report_mode: 'grid' },
    { base_report_mode: null },
    { base_report_mode: true },
    { base_report_mode: 'stock', task_settings_layout: 'grid' },
    { christmas_mode: 'ON', halloween_mode: 'auto' },
    { christmas_mode: 'on', halloween_mode: 'on' },
    { christmas_mode: null },
    { christmas_mode: 1 },
    { christmas_mode: ['on'] },
    { halloween_mode: null },
    { halloween_mode: true },
    { halloween_mode: 1 },
    { halloween_mode: [] },
    { halloween_mode: {} },
    { halloween_mode: 'ON', software_version_display: 'channel' },
    { halloween_mode: ' off ' },
    { halloween_mode: 'disabled' },
    { halloween_mode: 'on', software_version_display: 'invalid' },
    { running_log_layout: null },
    { running_log_layout: 'custom:split:daily,log,screenshot,tasks|' },
    { running_log_layout: 'custom:single:daily,daily,log,tasks', task_queue_display: 'names' }
  ])('rejects invalid appearance update %j without partial writes', async (payload) => {
    const data = createPreviewData({})
    const original = structuredClone(data.appearance)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    await expect(
      client.put('/gui/appearance', JSON.stringify(payload), {
        headers: { 'Content-Type': 'application/json' }
      })
    ).rejects.toMatchObject({
      response: { status: 400 }
    })
    expect(data.appearance).toEqual(original)
  })

  it('switches holidays from two pages that loaded the same initial choices', async () => {
    const data = createPreviewData({})
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const get = vi.spyOn(axios, 'get').mockImplementation(client.get)
    const put = vi.spyOn(axios, 'put').mockImplementation(client.put)
    const first = useGuiStore(createPinia())
    const second = useGuiStore(createPinia())
    try {
      await Promise.all([first.load(), second.load()])
      expect(await first.setChristmasMode('on')).toBe(true)
      expect(await second.setHalloweenMode('on')).toBe(true)
      expect(data.appearance).toMatchObject({ christmas_mode: 'auto', halloween_mode: 'on' })
      expect(second.christmasMode).toBe('auto')
      expect(second.halloweenMode).toBe('on')
      expect(await first.setChristmasMode('off')).toBe(true)
      expect(first.halloweenMode).toBe('on')
      expect(data.appearance.christmas_mode).toBe('off')
    } finally {
      get.mockRestore()
      put.mockRestore()
      first.$dispose()
      second.$dispose()
    }
  })

  it.each(['halloween_mode', 'christmas_mode'])(
    'stores %s independently of other preferences',
    async (key) => {
      const data = createPreviewData({ theme: 'light' })
      const original = structuredClone(data.appearance)
      const client = axios.create({ adapter: createPreviewAdapter(data) })
      for (const mode of ['off', 'on', 'auto']) {
        await expect(client.put('/gui/appearance', { [key]: mode })).resolves.toMatchObject({
          data: { [key]: mode }
        })
        expect((await client.get('/gui/appearance')).data).toEqual({
          ...original,
          [key]: mode
        })
      }
      await client.put('/gui/appearance', { [key]: 'off' })
      await client.put('/gui/appearance', { software_version_language: 'zh' })
      expect((await client.get('/gui/appearance')).data[key]).toBe('off')
      expect(data.config).toEqual({ theme: 'light' })
    }
  )

  it('stores the base report mode preference and rejects unknown modes', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    expect((await client.get('/gui/appearance')).data.base_report_mode).toBe('standard')
    await client.put('/gui/appearance', { base_report_mode: 'stock' })
    expect((await client.get('/gui/appearance')).data).toMatchObject({
      software_version_display: 'version',
      task_settings_layout: 'checklist',
      base_report_mode: 'stock'
    })
    await expect(
      client.put('/gui/appearance', { base_report_mode: 'dividend' })
    ).rejects.toMatchObject({ response: { status: 400 } })
    expect((await client.get('/gui/appearance')).data.base_report_mode).toBe('stock')
    await client.put('/gui/appearance', { base_report_mode: 'standard' })
    expect((await client.get('/gui/appearance')).data.base_report_mode).toBe('standard')
    expect(data.config).toEqual({ theme: 'light' })
  })

  it('opens the stock mode from the preview URL parameter', () => {
    try {
      vi.stubGlobal('location', { search: '?base_report_mode=stock' })
      expect(createPreviewData({}).appearance.base_report_mode).toBe('stock')
    } finally {
      vi.unstubAllGlobals()
    }
    expect(createPreviewData({}).appearance.base_report_mode).toBe('standard')
  })

  it('serves a self-consistent daily order mix for the base report preview', async () => {
    const data = createPreviewData({})
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const report = (await client.get('/report/getReportData')).data
    const trading = (await client.get('/report/trading_history')).data
    expect(report).toHaveLength(30)
    expect(trading).toHaveLength(report.length)
    const trades = new Map(trading.map((row) => [row['日期'], row]))
    for (const row of report) {
      const trade = trades.get(row['日期'])
      expect(trade, row['日期']).toBeTruthy()
      let knownAmount = 0
      let knownCount = 0
      for (const type of ORDER_TYPES) {
        const count = trade[type] ?? 0
        expect(Number.isInteger(count) && count >= 0, `${row['日期']} ${type}`).toBe(true)
        knownAmount += count * ORDER_PRICES[type]
        knownCount += count
      }
      expect(knownAmount).toBeGreaterThan(0)
      expect(row['龙门币订单']).toBeGreaterThanOrEqual(knownAmount)
      expect(row['龙门币订单数']).toBeGreaterThanOrEqual(knownCount)
      expect(row['每单获取龙门币']).toBe(Math.round(row['龙门币订单'] / row['龙门币订单数']))
    }
  })

  it('groups recorded order samples into hourly, four-hour and game-day candles', async () => {
    const data = createPreviewData({})
    data.baseReport.trading = [{ 日期: '2026-10-28', 但书_2000: 1, 但书_2500: 2 }]
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const params = { startDate: '2026-10-28', endDate: '2026-10-28', period: '1h' }
    const hourly = (await client.get('/report/order-candles', { params })).data
    expect(hourly.candles).toHaveLength(24)
    expect(hourly.candles[0]).toMatchObject({ open: 2000, close: 2000, count: 1 })
    expect(hourly.candles[3]).toMatchObject({ open: null, mean: null, count: 0 })
    const fourHour = (
      await client.get('/report/order-candles', { params: { ...params, period: '4h' } })
    ).data
    expect(fourHour.candles).toHaveLength(6)
    expect(fourHour.candles[0]).toMatchObject({
      open: 2000,
      high: 2500,
      low: 2000,
      close: 2500,
      count: 3,
      amount: 7000
    })
    expect(fourHour.candles[0].mean).toBeCloseTo(7000 / 3)
    const daily = (
      await client.get('/report/order-candles', { params: { ...params, period: 'day' } })
    ).data
    expect(daily.candles).toHaveLength(1)
    expect(daily.recordedCount).toBe(3)
    expect(daily.amount).toBe(7000)
    await expect(
      client.get('/report/order-candles', { params: { ...params, period: 'minute' } })
    ).rejects.toMatchObject({ response: { status: 400 } })
  })

  it('omits embedded instance controls from the preview bridge', () => {
    const originalAdapter = axios.defaults.adapter
    try {
      const target = { innerWidth: 1280, innerHeight: 800 }
      installPreviewBackend({}, target)
      expect(target.pywebview.api).not.toHaveProperty('get_instances')
      expect(target.pywebview.api.get_platform).toBeTypeOf('function')
      expect(target.pywebview.api.get_window_launch_mode).toBeTypeOf('function')
    } finally {
      axios.defaults.adapter = originalAdapter
    }
  })

  it.each([
    ['get', '/instances'],
    ['post', '/instances/actions']
  ])(
    'rejects unsupported embedded instance API %s %s without changing preview state',
    async (method, path) => {
      const data = createPreviewData({ theme: 'light' })
      const original = structuredClone(data)
      const client = axios.create({ adapter: createPreviewAdapter(data) })
      await expect(
        client.request({ method, url: path, data: { action: 'start', idx: 0 } })
      ).rejects.toMatchObject({
        code: 'ERR_PREVIEW_OPERATION',
        response: { status: 405 }
      })
      expect(data).toEqual(original)
    }
  )

  it('provides read-only task configuration defaults without claiming a completed device test', async () => {
    const data = createPreviewData({ maa_conn_preset: 'General' })
    const original = structuredClone(data)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const presets = (await client.get('/maa-conn-preset')).data
    expect(presets).toEqual(['General', 'MowerBridge'])
    expect(data.config.maa_conn_preset).toBe('General')
    presets.push('changed response')
    expect((await client.get('/maa-conn-preset')).data).toEqual(['General', 'MowerBridge'])
    const status = (await client.get('/device/performance-test')).data
    expect(status).toMatchObject({ status: 'idle', id: null })
    expect(status.message).toContain('离线预览')
    expect(status).not.toHaveProperty('recommended_mode')
    expect(status).not.toHaveProperty('device')
    status.status = 'passed'
    expect((await client.get('/device/performance-test')).data.status).toBe('idle')
    expect(data).toEqual(original)
  })

  it('keeps device and MAA operations unavailable after loading task configuration examples', async () => {
    const data = createPreviewData({ maa_conn_preset: 'General' })
    const original = structuredClone(data)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    await client.get('/maa-conn-preset')
    await client.get('/device/performance-test')
    for (const [method, path] of [
      ['post', '/maa-conn-preset'],
      ['post', '/device/performance-test'],
      ['delete', '/device/performance-test'],
      ['get', '/device/performance-test/screenshot'],
      ['get', '/check-maa'],
      ['get', '/check-maa/status'],
      ['post', '/maa-update/check'],
      ['post', '/maa-update/start'],
      ['post', '/maa-resource-update/check'],
      ['post', '/maa-resource-update/start']
    ]) {
      await expect(client.request({ method, url: path, data: {} })).rejects.toMatchObject({
        code: 'ERR_PREVIEW_OPERATION',
        response: { status: 405 }
      })
    }
    expect(data).toEqual(original)
  })

  it('loads backend-shaped settings and keeps notification edits in memory', async () => {
    const initial = { webview: { scale: 1.25 }, recipient: '', custom_smtp_server: {}, ai_type: '' }
    const original = structuredClone(initial)
    const data = createPreviewData(createPreviewConfiguration(initial))
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const config = (await client.get('/conf')).data
    expect(config).toMatchObject({
      webview: { scale: 1.25, tray: true },
      recipient: [],
      custom_smtp_server: {
        enable: false,
        server: '',
        encryption: 'starttls',
        ssl_port: 587
      },
      ai_type: 'deepseek'
    })
    await client.patch('/conf', {
      recipient: ['preview@example.invalid'],
      custom_smtp_server: { enable: true, server: 'smtp.example.invalid' },
      ai_type: 'custom-local'
    })
    expect((await client.get('/conf')).data).toMatchObject({
      recipient: ['preview@example.invalid'],
      custom_smtp_server: {
        enable: true,
        server: 'smtp.example.invalid',
        encryption: 'starttls',
        ssl_port: 587
      },
      ai_type: 'custom-local'
    })
    expect(initial).toEqual(original)
    for (const [method, path] of [
      ['get', '/test-email'],
      ['get', '/config-backup/export'],
      ['post', '/config-backup/import']
    ]) {
      await expect(client.request({ method, url: path })).rejects.toMatchObject({
        code: 'ERR_PREVIEW_OPERATION',
        response: { status: 405 }
      })
    }
  })

  it('exposes process confirmation examples while refusing to execute their actions', async () => {
    const data = createPreviewData({ theme: 'light' })
    const original = structuredClone(data)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    expect((await client.get('/process-control/info')).data).toMatchObject({
      ok: true,
      supported: true,
      running: true,
      name: '离线预览'
    })
    expect((await client.get('/process-control/info')).data.message).toContain('离线预览')
    for (const action of ['restart_resume', 'restart', 'stop']) {
      await expect(client.post('/process-control/action', { action })).rejects.toMatchObject({
        code: 'ERR_PREVIEW_OPERATION',
        response: { status: 405 }
      })
    }
    expect(data).toEqual(original)
    data.status = 'stopped'
    expect((await client.get('/process-control/info')).data.running).toBe(false)
  })

  it('keeps desktop preferences isolated in each preview bridge', async () => {
    const originalAdapter = axios.defaults.adapter
    try {
      const config = { webview: { tray: true } }
      const target = { innerWidth: 1280, innerHeight: 800 }
      installPreviewBackend(config, target)
      const api = target.pywebview.api
      expect(await api.get_close_preference()).toEqual({
        choice: 'tray',
        remember: false,
        tray_enabled: true
      })
      await expect(api.set_close_preference('exit', true)).resolves.toBe(true)
      await expect(api.set_window_launch_mode('maximized')).resolves.toBe(true)
      expect(await api.get_close_preference()).toMatchObject({ choice: 'exit', remember: true })
      expect(await api.get_window_launch_mode()).toBe('maximized')
      await expect(api.set_close_preference('unknown', true)).rejects.toThrow()
      await expect(api.set_close_preference('tray', 'true')).rejects.toThrow()
      await expect(api.set_window_launch_mode('unknown')).rejects.toThrow('窗口启动状态设置无效')
      expect(await api.get_window_launch_mode()).toBe('maximized')
      expect(config).toEqual({ webview: { tray: true } })

      const other = { innerWidth: 1024, innerHeight: 768 }
      installPreviewBackend({ webview: { tray: false } }, other)
      expect(await other.pywebview.api.get_window_launch_mode()).toBe('last')
      expect(await other.pywebview.api.get_close_preference()).toMatchObject({
        remember: false,
        tray_enabled: false
      })
      await expect(other.pywebview.api.set_close_preference('tray', true)).rejects.toThrow(
        '托盘图标未启用'
      )
      expect(await api.get_close_preference()).toMatchObject({ choice: 'exit', remember: true })
    } finally {
      axios.defaults.adapter = originalAdapter
    }
  })

  it('keeps proxy edits in adapter memory and returns the real settings response shape', async () => {
    const data = createPreviewData({ theme: 'light' })
    const original = structuredClone(data)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const options = { headers: { 'X-Mower-Settings': '1' } }
    expect((await client.get('/network/settings')).data).toEqual({
      ok: true,
      http_proxy: '',
      github_proxy: '',
      github_token: ''
    })
    const saved = (
      await client.post(
        '/network/settings',
        { http_proxy: ' socks5h://127.0.0.1:7897/ ', github_proxy: ' https://proxy.example ' },
        options
      )
    ).data
    expect(saved).toEqual({
      ok: true,
      http_proxy: 'socks5h://127.0.0.1:7897',
      github_proxy: 'https://proxy.example/',
      github_token: ''
    })
    expect((await client.get('/network/settings')).data).toEqual(saved)
    expect(data).toEqual(original)
    const reset = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    expect((await reset.get('/network/settings')).data).toEqual({
      ok: true,
      http_proxy: '',
      github_proxy: '',
      github_token: ''
    })
    await client.post(
      '/network/settings',
      { http_proxy: '', github_proxy: '', github_token: 'github_pat_test' },
      options
    )
    expect((await client.get('/network/settings')).data.github_token).toBe('github_pat_test')
    await client.post('/network/settings', { http_proxy: '', github_proxy: '' }, options)
    expect((await client.get('/network/settings')).data.github_token).toBe('github_pat_test')
    await client.post(
      '/network/settings',
      { http_proxy: '', github_proxy: '', github_token: '' },
      options
    )
    expect((await client.get('/network/settings')).data.github_token).toBe('')
    expect((await client.get('/network/settings')).data.http_proxy).toBe('')
  })

  it.each(['/network/settings', '/network/test'])(
    'requires the settings intent header for preview POST %s',
    async (path) => {
      const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
      await expect(
        client.post(path, { http_proxy: 'http://127.0.0.1:7897', github_proxy: '' })
      ).rejects.toMatchObject({ response: { status: 403 } })
      expect((await client.get('/network/settings')).data).toEqual({
        ok: true,
        http_proxy: '',
        github_proxy: '',
        github_token: ''
      })
    }
  )

  it('rejects incomplete proxy settings without applying a partial edit', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    await expect(
      client.post(
        '/network/settings',
        { http_proxy: 'http://127.0.0.1:7897' },
        { headers: { 'X-Mower-Settings': '1' } }
      )
    ).rejects.toMatchObject({ response: { status: 400 } })
    expect((await client.get('/network/settings')).data).toEqual({
      ok: true,
      http_proxy: '',
      github_proxy: '',
      github_token: ''
    })
  })

  it('returns a labeled offline connection example using the saved proxy settings', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    const options = { headers: { 'X-Mower-Settings': '1' } }
    await client.post(
      '/network/settings',
      { http_proxy: 'http://127.0.0.1:7897', github_proxy: 'https://proxy.example/' },
      options
    )
    const result = (
      await client.post('/network/test', { http_proxy: 'http://unused.invalid' }, options)
    ).data
    expect(result).toEqual({
      ok: true,
      settings: {
        http_proxy: 'http://127.0.0.1:7897',
        github_proxy: 'https://proxy.example/',
        github_token: ''
      },
      results: [
        {
          label: 'GitHub 文件下载',
          ok: true,
          message: '离线预览 · 仅展示连接测试示例结果，未连接外网。',
          elapsed_ms: 128
        }
      ]
    })
  })

  it('serves sample daily records for the current game day in every record state', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const { data: daily } = await client.get('/daily-status')
    expect(daily.game_day).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(daily.source).toBe('live')
    expect(new Set(Object.values(daily.records))).toEqual(new Set(['done', 'attempted', 'pending']))
    expect(daily.activities.recruit).toMatchObject({
      last_checked_at: expect.stringMatching(/T09:30:00\+08:00$/u),
      next_eligible_at: expect.stringMatching(/T10:30:00\+08:00$/u)
    })
    expect(daily.activities['stage-plan']).toMatchObject({
      last_observation: { runner: 'mower', outcome: 'completed', executed_runs: 3 }
    })
    expect(daily.activities.long.progress).toEqual({
      completed: 1,
      total: 3,
      failed: false,
      rounds: 2,
      round_total: 5
    })
    daily.activities.recruit.last_checked_at = 'changed-response'
    expect(data.activities.recruit.last_checked_at).not.toBe('changed-response')
    data.status = 'stopped'
    expect((await client.get('/daily-status')).data.source).toBe('saved')
  })

  it('shows update controls and saves software settings without changing the input configuration', async () => {
    const data = createPreviewData({ theme: 'light' })
    const original = structuredClone(data.config)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    expect((await client.get('/status')).data.updates_enabled).toBe(true)
    const initial = (await client.get('/software-update/info')).data
    expect(initial).toMatchObject({
      ok: true,
      deployment: 'release',
      version: '4.1.6-preview',
      blockers: [],
      settings: { channel: 'beta', background: true, auto_check: false, auto_update: false },
      last_check: { available: true, version: '4.1.7-beta.1' }
    })
    expect(initial.channels.map(({ value }) => value)).toEqual(['stable', 'beta', 'dev'])

    await client.post('/software-update/settings', {
      channel: 'stable',
      background: false,
      auto_update: true
    })
    expect((await client.get('/software-update/info')).data.settings).toEqual({
      channel: 'stable',
      background: false,
      auto_check: true,
      auto_update: true
    })
    await client.post('/software-update/auto-check', {})
    expect((await client.get('/software-update/status')).data).toMatchObject({
      ok: true,
      status: 'idle',
      last_check: { channel: 'stable', version: '4.1.6-preview', available: false }
    })
    await client.post('/software-update/settings', { auto_check: false, auto_update: false })
    expect((await client.get('/software-update/info')).data.settings.auto_check).toBe(false)
    expect(data.config).toEqual(original)
    const reset = axios.create({ adapter: createPreviewAdapter(createPreviewData(original)) })
    expect((await reset.get('/software-update/info')).data.settings.channel).toBe('beta')
  })

  it('checks the selected software channel and retains its result for status reads', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    await client.post('/software-update/settings', { channel: 'dev' })
    const result = (await client.post('/software-update/check', { channel: 'dev' })).data
    expect(result).toMatchObject({
      ok: true,
      channel: 'dev',
      version: '4.1.7-beta.1',
      available: true,
      downgrade: false,
      check_id: 'preview-dev'
    })
    expect((await client.get('/software-update/status')).data.last_check).toEqual(result)
    await expect(
      client.post('/software-update/settings', { channel: 'unknown', background: false })
    ).rejects.toMatchObject({ response: { status: 400 } })
    expect((await client.get('/software-update/info')).data.settings).toMatchObject({
      channel: 'dev',
      background: true
    })
  })

  it('returns local resource details separately from the available update example', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    const local = (await client.get('/resource-version?local=1')).data
    expect(local).toEqual({
      current_version: 'v2026.10.17',
      current_display: '资源预览 · 当前'
    })
    expect((await client.get('/resource-version', { params: { local: 1 } })).data).toEqual(local)
    expect((await client.get('/resource-version')).data).toMatchObject({
      ...local,
      remote_version: 'v2026.10.20',
      remote_display: '资源预览 · 可更新',
      update_available: true
    })
    expect((await client.get('/resource/status')).data).toEqual({
      ok: true,
      job: { status: 'idle' }
    })
  })

  it.each([
    '/software-update/start',
    '/software-update/manual/inspect',
    '/software-update/cancel',
    '/resource/install',
    '/resource-update/manual',
    '/restart'
  ])('keeps %s unavailable after preview update checks', async (path) => {
    const data = createPreviewData({ theme: 'light' })
    const original = structuredClone(data)
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    await client.post('/software-update/check', { channel: 'beta' })
    await client.get('/resource-version')
    await expect(client.post(path, { check_id: 'preview-beta' })).rejects.toMatchObject({
      code: 'ERR_PREVIEW_OPERATION',
      response: { status: 405 }
    })
    expect((await client.get('/software-update/status')).data.status).toBe('idle')
    expect(data).toEqual(original)
  })

  it('provides grouped configuration selection and refuses changes during a run', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const { data: profiles } = await client.get('/config-profiles')
    expect(profiles).toMatchObject({ active_id: 'preview-default', generation: '0', busy: true })
    expect(profiles.groups).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ key: 'device', section: '连接与运行' }),
        expect.objectContaining({ key: 'normal_plan', section: '排班与计划' })
      ])
    )
    await expect(
      client.post('/config-profiles', { name: '新配置', inherit: [] })
    ).rejects.toMatchObject({ response: { status: 423 } })
    expect((await client.get('/config-profiles')).data.profiles).toHaveLength(1)
  })

  it('creates, renames and switches example configurations while rejecting stale saves', async () => {
    const data = createPreviewData({ theme: 'light', device: { instance_id: '0' } })
    data.status = 'stopped'
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    client.defaults.headers.common['X-Mower-Config-Generation'] = '0'
    await client.patch('/conf', { theme: 'dark', device: { instance_id: '2' } })
    const { data: created } = await client.post('/config-profiles', {
      name: '示例副本',
      inherit: ['appearance']
    })
    expect(data.config).toEqual({ theme: 'dark', device: { instance_id: '0' } })
    expect(created.profiles).toHaveLength(2)
    await expect(client.patch('/conf', { theme: 'light' })).rejects.toMatchObject({
      response: { status: 409, data: { code: 'configuration_changed' } }
    })
    client.defaults.headers.common['X-Mower-Config-Generation'] = created.generation
    const { data: renamed } = await client.patch(`/config-profiles/${created.active_id}`, {
      name: '已重命名'
    })
    expect(renamed.profiles.find((profile) => profile.id === created.active_id).name).toBe(
      '已重命名'
    )
    const { data: switched } = await client.post('/config-profiles/preview-default/activate', {
      keep: []
    })
    expect(switched.active_id).toBe('preview-default')
    expect(data.config).toEqual({ theme: 'dark', device: { instance_id: '2' } })
  })

  it('round trips exported preview ZIPs entirely within the offline adapter', async () => {
    const data = createPreviewData({ theme: 'dark' })
    data.status = 'stopped'
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    client.defaults.headers.common['X-Mower-Config-Generation'] = '0'
    const { data: file } = await client.get('/config-profiles/export')
    expect(file.type).toBe('application/zip')
    const form = new FormData()
    form.append('backup', file, 'preview.zip')
    form.append('name', 'ZIP 示例')
    form.append('keep', '[]')
    const { data: imported } = await client.post('/config-profiles/import', form)
    expect(imported.profiles.find((profile) => profile.id === imported.active_id).name).toBe(
      'ZIP 示例'
    )
    expect(data.config.theme).toBe('dark')
    expect(data.status).toBe('stopped')
  })

  it('renders preview long-task times with the real time picker without changing the store snapshot', async () => {
    const initial = { maa_rg_sleep_min: '00:00', maa_rg_sleep_max: '00:00' }
    const data = createPreviewData(createPreviewConfiguration(initial))
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const { data: config } = await client.get('/conf')
    const app = createSSRApp({
      render: () =>
        h('div', [
          h(NTimePicker, { format: 'H:mm', formattedValue: config.maa_rg_sleep_min }),
          h(NTimePicker, { format: 'H:mm', formattedValue: config.maa_rg_sleep_max })
        ])
    })
    setupSsrStyles(app)

    await expect(renderToString(app)).resolves.toContain('0:00')
    expect(initial).toEqual({ maa_rg_sleep_min: '00:00', maa_rg_sleep_max: '00:00' })
  })

  it('preserves an injected native bridge and waits for late desktop injection', () => {
    const originalAdapter = axios.defaults.adapter
    try {
      const api = { get_platform: vi.fn() }
      const target = { innerWidth: 1280, innerHeight: 800, pywebview: { api } }
      installPreviewBackend({}, target)
      expect(target.pywebview.api).toBe(api)
      const pending = {
        innerWidth: 1280,
        innerHeight: 800,
        location: { search: '?native_preview=1' }
      }
      installPreviewBackend({}, pending)
      expect(pending.pywebview).toBeUndefined()
      pending.pywebview = { api }
      expect(pending.pywebview.api).toBe(api)
    } finally {
      axios.defaults.adapter = originalAdapter
    }
  })
  it('serves filled log, task and screenshot data without a transport', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    expect(data.logs.length).toBeGreaterThanOrEqual(50)
    const logText = (line) =>
      typeof line === 'string' ? line : [line.t, line.level, line.msg].filter(Boolean).join(' ')
    for (const level of ['INFO', 'WARNING', 'ERROR'])
      expect(data.logs.some((line) => logText(line).includes(level))).toBe(true)
    expect(data.logs.some((line) => line.group === 'recognition')).toBe(true)
    expect(data.logs.some((line) => line.room === 'room_1_1')).toBe(true)
    const { data: tasks } = await client.get('http://real-backend.invalid/task')
    expect(tasks).toHaveLength(5)
    expect(
      tasks.every((task) => task.time.includes('T') && task.plan && task.type.display_value)
    ).toBe(true)
    const { data: image } = await client.get('/screenshot/latest')
    expect(image.type).toBe('image/svg+xml')
    expect(await image.text()).toContain('离线预览 · 示例截图')
  })

  it.each([
    ['running', true, 'running'],
    ['stopped', false, 'closed']
  ])(
    'reports the %s preview state without claiming a connected device',
    async (status, active, deviceStatus) => {
      const data = createPreviewData({ device: { last_serial: '127.0.0.1:16384' } })
      data.status = status
      const original = structuredClone(data)
      const client = axios.create({ adapter: createPreviewAdapter(data) })

      const { data: result } = await client.get('http://real-backend.invalid/device/status')

      expect(result).toMatchObject({
        host_platform: 'windows',
        active,
        status: deviceStatus,
        serial: '',
        readiness: null,
        managed_instance_presets: [],
        preflight: {
          kind: 'preflight',
          ok: false,
          error: { code: 'preview_unavailable' }
        }
      })
      expect(result.preflight.error.message).toContain('离线预览')
      expect(data).toEqual(original)
    }
  )

  it('returns an explicit unavailable preflight result without saving or starting a device', async () => {
    const data = createPreviewData({
      device: { preset_id: 'manual.other', last_serial: '127.0.0.1:16384' }
    })
    data.status = 'stopped'
    const original = structuredClone(data)
    const requests = []
    const client = axios.create({ adapter: createPreviewAdapter(data, requests) })

    const { data: result } = await client.post('http://real-backend.invalid/device/preflight', {
      device: { preset_id: 'windows.mumu12', instance_id: '0', last_serial: '' },
      start_manager: true
    })

    expect(result).toMatchObject({
      kind: 'preflight',
      ok: false,
      status: 'unavailable',
      serial: '',
      error: { code: 'preview_unavailable', action: 'none', fields: [] }
    })
    expect(result.error.message).toContain('不能连接或检测真实设备')
    expect(data).toEqual(original)
    expect(requests).toEqual([{ method: 'POST', path: '/device/preflight' }])
  })

  it.each([
    '/device/start',
    '/device/discover',
    '/device/avd/start',
    '/device/redroid/start',
    '/device/genymotion/start'
  ])('keeps %s unavailable in offline preview', async (path) => {
    const data = createPreviewData({ device: { last_serial: '127.0.0.1:16384' } })
    const original = structuredClone(data)
    const client = axios.create({ adapter: createPreviewAdapter(data) })

    await expect(client.post(path, {})).rejects.toMatchObject({
      code: 'ERR_PREVIEW_OPERATION',
      response: { status: 405 }
    })
    expect(data).toEqual(original)
  })

  it('keeps preview edits in memory and rejects unprovided actions', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    await client.patch('/conf', { theme: 'dark' })
    expect((await client.get('/conf')).data.theme).toBe('dark')
    await expect(client.post('/device/start', {})).rejects.toMatchObject({
      code: 'ERR_PREVIEW_OPERATION',
      response: { status: 405 }
    })
    await expect(client.get('/stop')).rejects.toMatchObject({ code: 'ERR_PREVIEW_OPERATION' })
  })

  it('delivers the fixture through the WebSocket API without opening a connection', () => {
    vi.useFakeTimers()
    const Socket = previewWebSocket(['INFO preview', 'ERROR preview'])
    const socket = new Socket('ws://real-backend.invalid/log')
    const listener = vi.fn()
    socket.addEventListener('message', listener)
    vi.runAllTimers()
    expect(JSON.parse(listener.mock.calls[0][0].data)).toEqual({
      type: 'log',
      data: 'INFO preview\nERROR preview'
    })
    socket.close()
    expect(socket.readyState).toBe(Socket.CLOSED)
  })

  it('delivers structured records when the fixture uses log objects', () => {
    vi.useFakeTimers()
    const records = [
      {
        t: '2026-11-02 18:00:00,000',
        level: 'INFO',
        msg: 'Scene 9998: 场景跳转时的等待界面',
        group: 'recognition'
      }
    ]
    const Socket = previewWebSocket(records)
    const socket = new Socket('ws://real-backend.invalid/log')
    const listener = vi.fn()
    socket.addEventListener('message', listener)
    vi.runAllTimers()
    const payload = JSON.parse(listener.mock.calls[0][0].data)
    expect(payload.data).toBe('2026-11-02 18:00:00,000 INFO Scene 9998: 场景跳转时的等待界面')
    expect(payload.records).toEqual(records)
    socket.close()
    expect(socket.readyState).toBe(Socket.CLOSED)
  })
})

describe('成长规划离线示例', () => {
  function growthClient() {
    return axios.create({
      adapter: createPreviewAdapter(createPreviewData(createPreviewConfiguration({})))
    })
  }

  it('列表接口不携带材料明细，详情接口带材料与目标', async () => {
    const client = growthClient()
    const list = await client.get('/mastery-recommendation', { params: { materials: 0 } })
    expect(list.data.has_data).toBe(true)
    expect(list.data.operators.length).toBeGreaterThan(10)
    const operator = list.data.operators.find((entry) => entry.recommendations.length)
    expect(operator.recommendations[0]).not.toHaveProperty('targets')
    const detail = await client.get('/mastery-recommendation', {
      params: { char_id: operator.char_id }
    })
    expect(detail.data.operators[0].recommendations[0].targets).toBeTruthy()
    expect(detail.data).not.toHaveProperty('goals')
  })

  it('养成计划、目标与顺序的修改只保存在预览内存中', async () => {
    const client = growthClient()
    const plan = await client.get('/mastery-plan')
    expect(plan.data.plans.length).toBeGreaterThan(0)
    const target = plan.data.plans[0]
    const added = await client.post('/mastery-plan', {
      planning: true,
      items: [
        {
          char_id: target.char_id,
          name: target.name,
          skill_index: 0,
          target_level: 2
        }
      ]
    })
    expect(['added', 'existing']).toContain(added.data.results[0].status)
    const goals = await client.post('/growth-plan', {
      char_id: target.char_id,
      module_id: 'elite2',
      selected: true
    })
    expect(goals.data.goals.some((goal) => goal.module_id === 'elite2')).toBe(true)
    const order = await client.get('/growth-crafting-order')
    expect(Array.isArray(order.data.planning_items)).toBe(true)
    expect(Array.isArray(order.data.items)).toBe(true)
    const survey = await client.get('/growth-survey')
    expect(survey.data.operators.length).toBeGreaterThan(10)
  })

  it('提供工作区需要的干员名列表与工作室状态', async () => {
    const client = growthClient()
    const names = await client.get('/operator')
    expect(names.data.length).toBeGreaterThan(10)
    const status = await client.get('/workshop-status')
    expect(status.data).toHaveProperty('execution')
    await expect(client.get('/growth-not-provided')).rejects.toMatchObject({
      code: 'ERR_PREVIEW_OPERATION'
    })
  })

  it('同阶段升级保留在完整计划中，跨阶段升级才进入合成列表', async () => {
    const client = growthClient()
    const list = await client.get('/mastery-recommendation', { params: { materials: 0 } })
    const leveling = list.data.operators.find(
      (operator) =>
        operator.elite === 2 &&
        operator.level < operator.level_goals.find((goal) => goal.id === 'elite2_max')?.level
    )
    const promotion = list.data.operators.find(
      (operator) => operator.elite < 2 && operator.level_goals.some((goal) => goal.id === 'elite2')
    )
    expect(leveling).toBeTruthy()
    expect(promotion).toBeTruthy()
    await client.post('/growth-plan', {
      char_id: leveling.char_id,
      module_id: 'elite2_max',
      selected: true
    })
    await client.post('/growth-plan', {
      char_id: promotion.char_id,
      module_id: 'elite2',
      selected: true
    })
    const { data: order } = await client.get('/growth-crafting-order')
    const levelingKey = `goal:${leveling.char_id}:elite2_max`
    const promotionKey = `goal:${promotion.char_id}:elite2`
    expect(order.planning_items.find((item) => item.key === levelingKey)).toMatchObject({
      crafting_required: false,
      label: leveling.level_goals.find((goal) => goal.id === 'elite2_max').label
    })
    expect(order.items.some((item) => item.key === levelingKey)).toBe(false)
    expect(order.planning_items.find((item) => item.key === promotionKey)).toMatchObject({
      crafting_required: true
    })
    expect(order.items.some((item) => item.key === promotionKey)).toBe(true)
  })

  it('失败计划保留失败原因并排除在可执行顺序之外', async () => {
    const client = growthClient()
    const { data: plans } = await client.get('/mastery-plan')
    const failed = plans.plans.find((plan) => plan.status === 'failed')
    expect(failed.failed_reason).toBeTruthy()
    const { data: order } = await client.get('/growth-crafting-order')
    expect(order.planning_items.some((item) => item.plan_id === failed.id)).toBe(false)
    expect(order.items.some((item) => item.plan_id === failed.id)).toBe(false)
  })

  it('既有计划和新建计划的辅助工时都使用小时', async () => {
    const client = growthClient()
    const { data: initial } = await client.get('/mastery-plan')
    const existing = initial.plans.find((plan) => plan.name === '泥岩')
    expect(existing.support_plan.stages.map((stage) => stage.hours)).toEqual([4.57, 9.14, 15])
    expect(existing.support_plan.hours).toBe(28.71)

    const { data: added } = await client.post('/mastery-plan', {
      planning: true,
      items: [{ char_id: 'char_2023_ling', name: '令', skill_index: 0, target_level: 3 }]
    })
    expect(added.results[0].status).toBe('added')
    const { data: updated } = await client.get('/mastery-plan')
    const created = updated.plans.find((plan) => plan.id === added.results[0].id)
    expect(created.support_plan.stages.map((stage) => stage.hours)).toEqual([4.57, 9.14, 15])
    expect(created.support_plan.hours).toBe(28.71)
  })
})
