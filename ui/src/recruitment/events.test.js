import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  collapseRepeatedEvents,
  createRecruitmentEvents,
  emptyEvents,
  EVENT_PAGE_SIZE,
  isImportantEvent,
  isRawObservation,
  mergeEvents,
  normalizeEventsPage
} from './events'

afterEach(() => vi.useRealTimers())

function event(id, overrides = {}) {
  return {
    id,
    kind: 'tags_observed',
    slot: 1,
    occurred_at: 1793100000 + id,
    payload: {},
    ...overrides
  }
}

describe('公招事件分页读取', () => {
  it('只接受带 events 数组的响应，并裁剪缺少 id 的条目', () => {
    expect(emptyEvents()).toEqual({ events: [], next_cursor: 0, has_more: false })
    const page = normalizeEventsPage({
      events: [event(2), { kind: 'bad' }, null, event(1)],
      next_cursor: 2,
      has_more: true
    })
    expect(page.events.map((row) => row.id)).toEqual([2, 1])
    expect(page.next_cursor).toBe(2)
    expect(page.has_more).toBe(true)
    const fallback = normalizeEventsPage({ events: [event(3)] })
    expect(fallback.next_cursor).toBe(3)
    expect(fallback.has_more).toBe(false)
    expect(() => normalizeEventsPage(null)).toThrow('公招事件格式无效')
    expect(() => normalizeEventsPage({ events: 'bad' })).toThrow()
  })

  it('按 id 倒序合并并去重，同一事件只保留一条', () => {
    const merged = mergeEvents(
      [event(5), event(3)],
      [event(4), event(3, { kind: 'decision' }), event(6)]
    )
    expect(merged.map((row) => row.id)).toEqual([6, 5, 4, 3])
    expect(merged.find((row) => row.id === 3).kind).toBe('decision')
    expect(mergeEvents([], [])).toEqual([])
  })

  it('正向翻页请求 after_id 与 limit，追加结果并保留已读事件', async () => {
    const client = {
      get: vi
        .fn()
        .mockResolvedValueOnce({
          data: { events: [event(2), event(1)], next_cursor: 2, has_more: true }
        })
        .mockResolvedValueOnce({
          data: { events: [event(4), event(3)], next_cursor: 4, has_more: false }
        })
    }
    const state = createRecruitmentEvents(client, { limit: 50 })
    expect(await state.load()).toBe(true)
    expect(client.get).toHaveBeenCalledWith(expect.stringContaining('/recruitment/events'), {
      params: { after_id: 0, limit: 50 },
      timeout: 15000
    })
    expect(await state.load(2)).toBe(true)
    expect(state.data.value.map((row) => row.id)).toEqual([4, 3, 2, 1])
    expect(state.loaded.value).toBe(true)
    expect(state.loading.value).toBe(false)
  })

  it('事件查询保留日期、类型和公招位，切换日期后忽略上次尚未返回的请求', async () => {
    let receive
    const client = {
      get: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              receive = resolve
            })
        )
        .mockResolvedValueOnce({ data: { events: [event(10)], next_cursor: 10, has_more: true } })
        .mockResolvedValueOnce({ data: { events: [event(20)], has_more: false } })
    }
    const state = createRecruitmentEvents(client, { limit: 200 })
    const filter = { start: 20, end: 30, slot: 1, kind: 'result_observed' }
    const old = state.load(0, { ...filter, start: 10, end: 20 })
    state.reset()
    await state.load(0, filter)
    receive({ data: { events: [event(1)], has_more: false } })
    expect(await old).toBe(false)
    expect(state.nextCursor.value).toBe(10)
    await state.load(state.nextCursor.value, filter)
    expect(client.get.mock.calls.at(-1)[1].params).toEqual({ ...filter, limit: 200, after_id: 10 })
    expect(state.nextCursor.value).toBeNull()
    expect(state.data.value.map((item) => item.id)).toEqual([20, 10])
  })

  it('加载更早记录优先用 before_id 补拉紧邻的更早一页，并去重', async () => {
    const client = {
      get: vi.fn().mockResolvedValueOnce({
        data: { events: [event(60), event(59), event(58)], next_cursor: 60, has_more: true }
      })
    }
    const state = createRecruitmentEvents(client, { limit: 50 })
    await state.load(0)
    client.get.mockResolvedValueOnce({
      data: {
        events: [event(54), event(53), event(52), event(51), event(50)],
        next_cursor: 54,
        has_more: true
      }
    })
    expect(await state.loadOlder(55)).toBe(true)
    expect(client.get).toHaveBeenLastCalledWith(expect.stringContaining('/recruitment/events'), {
      params: { before_id: 55, limit: 50 },
      timeout: 15000
    })
    expect(state.data.value.map((row) => row.id)).toEqual([60, 59, 58, 54, 53, 52, 51, 50])
    expect(state.olderExhausted.value).toBe(false)
  })

  it('before_id 页没有更多更早记录时标记取完', async () => {
    const client = {
      get: vi
        .fn()
        .mockResolvedValueOnce({
          data: { events: [event(10), event(9)], next_cursor: 10, has_more: true }
        })
        .mockResolvedValueOnce({
          data: { events: [event(5), event(4)], next_cursor: 5, has_more: false }
        })
    }
    const state = createRecruitmentEvents(client)
    await state.load(0)
    expect(await state.loadOlder(9)).toBe(true)
    expect(state.data.value.map((row) => row.id)).toEqual([10, 9, 5, 4])
    expect(state.olderExhausted.value).toBe(true)
  })

  it('历史记录的 id 存在大幅间隔时仍逐页读取', async () => {
    const client = {
      get: vi
        .fn()
        .mockResolvedValueOnce({
          data: { events: [event(110), event(490)], next_cursor: 110, has_more: true }
        })
        .mockResolvedValueOnce({
          data: { events: [event(2), event(7)], next_cursor: 2, has_more: false }
        })
    }
    const state = createRecruitmentEvents(client, { limit: 2 })
    expect(await state.loadOlder(1000)).toBe(true)
    expect(await state.loadOlder(110)).toBe(true)
    expect(client.get.mock.calls.map(([, options]) => options.params)).toEqual([
      { before_id: 1000, limit: 2 },
      { before_id: 110, limit: 2 }
    ])
    expect(state.data.value.map((row) => row.id)).toEqual([490, 110, 7, 2])
    expect(state.olderExhausted.value).toBe(true)
  })

  it('分页响应超出边界时保留已读记录并允许重试', async () => {
    const client = {
      get: vi
        .fn()
        .mockResolvedValueOnce({
          data: { events: [event(40)], next_cursor: 40, has_more: true }
        })
        .mockResolvedValueOnce({
          data: { events: [event(20), event(40)], next_cursor: 20, has_more: false }
        })
    }
    const state = createRecruitmentEvents(client)
    await state.loadOlder(50)
    expect(await state.loadOlder(40)).toBe(false)
    expect(state.data.value.map((row) => row.id)).toEqual([40])
    expect(state.olderExhausted.value).toBe(false)
    expect(state.error.value).toBe('读取招募记录失败')
    expect(client.get).toHaveBeenCalledTimes(2)
  })

  it('没有更早记录时标记取完，不再重复请求无效页', async () => {
    const client = {
      get: vi.fn().mockResolvedValue({
        data: { events: [], next_cursor: 1, has_more: false }
      })
    }
    const state = createRecruitmentEvents(client, { limit: 50 })
    expect(await state.loadOlder(1)).toBe(false)
    expect(state.olderExhausted.value).toBe(true)
    expect(state.loaded.value).toBe(false)
    expect(state.error.value).toBe('')
  })

  it('读取失败保留已读记录并给出可重试提示', async () => {
    const client = {
      get: vi
        .fn()
        .mockResolvedValueOnce({ data: { events: [event(2)], next_cursor: 2, has_more: true } })
        .mockRejectedValueOnce(new Error('offline'))
    }
    const state = createRecruitmentEvents(client)
    await state.load(0)
    expect(await state.loadOlder(2)).toBe(false)
    expect(state.data.value.map((row) => row.id)).toEqual([2])
    expect(state.error.value).toBe('读取招募记录失败')
    expect(state.loading.value).toBe(false)
  })

  it('旧请求晚到不覆盖新数据，卸载后不再写状态', async () => {
    let resolveOld
    let resolveNew
    const client = {
      get: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveOld = resolve
            })
        )
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveNew = resolve
            })
        )
    }
    const state = createRecruitmentEvents(client)
    const stale = state.loadOlder(100)
    const current = state.loadOlder(80)
    resolveOld({ data: { events: [event(90)], next_cursor: 90, has_more: true } })
    await stale
    expect(state.data.value).toEqual([])
    resolveNew({ data: { events: [event(70)], next_cursor: 70, has_more: true } })
    await current
    expect(state.data.value.map((row) => row.id)).toEqual([70])
    expect(state.loading.value).toBe(false)

    let resolveLate
    const disposedClient = {
      get: vi.fn(
        () =>
          new Promise((resolve) => {
            resolveLate = resolve
          })
      )
    }
    const disposed = createRecruitmentEvents(disposedClient)
    const pending = disposed.loadOlder(50)
    disposed.dispose()
    resolveLate({ data: { events: [event(40)], next_cursor: 40, has_more: true } })
    expect(await pending).toBe(false)
    expect(disposed.data.value).toEqual([])
    expect(await disposed.loadOlder(50)).toBe(false)
    expect(disposedClient.get).toHaveBeenCalledTimes(1)
  })

  it('页大小可配置，首次正向翻页从 after_id 0 开始', async () => {
    const client = {
      get: vi.fn().mockResolvedValue({ data: { events: [], next_cursor: 0, has_more: false } })
    }
    const state = createRecruitmentEvents(client, { limit: 20 })
    await state.load(0)
    expect(client.get).toHaveBeenCalledWith(expect.any(String), {
      params: { after_id: 0, limit: 20 },
      timeout: 15000
    })
    // 默认页大小固定为 50，便于记录页与后端上游示例对齐。
    expect(EVENT_PAGE_SIZE).toBe(50)
  })
})
describe('事件分类与连续重复折叠', () => {
  const row = (id, kind, extra = {}) => ({
    id,
    kind,
    slot: 1,
    occurred_at: 1793100000 + id,
    payload: {},
    ...extra
  })

  it('默认重点事件只保留招募结果、稀有标签、开始招募、刷新确认与手动决策', () => {
    expect(isImportantEvent(row(1, 'result_observed'))).toBe(true)
    expect(isImportantEvent(row(2, 'start_confirmed'))).toBe(true)
    expect(isImportantEvent(row(3, 'refresh_confirmed'))).toBe(true)
    expect(
      isImportantEvent(row(4, 'tags_observed', { payload: { tags: [{ tag: '高级资深干员' }] } }))
    ).toBe(true)
    expect(isImportantEvent(row(5, 'decision', { payload: { reason: 'manual_rare_tag' } }))).toBe(
      true
    )
    expect(
      isImportantEvent(row(6, 'tags_observed', { payload: { tags: [{ tag: '输出' }] } }))
    ).toBe(false)
    expect(isImportantEvent(row(7, 'slot_observed'))).toBe(false)
    expect(isImportantEvent(row(8, 'decision', { payload: { reason: 'calculated' } }))).toBe(false)
    expect(isImportantEvent(row(9, 'recognition_failed'))).toBe(false)
    expect(isImportantEvent(row(10, 'refresh_requested'))).toBe(false)
  })

  it('巡检筛选显示公招位状态和自动计算结果', () => {
    expect(isRawObservation(row(1, 'slot_observed'))).toBe(true)
    expect(isRawObservation(row(2, 'recognition_failed'))).toBe(true)
    expect(isRawObservation(row(3, 'decision', { payload: { reason: 'calculated' } }))).toBe(true)
    expect(isRawObservation(row(4, 'decision', { payload: { reason: 'manual_five_star' } }))).toBe(
      false
    )
    expect(isRawObservation(row(5, 'result_observed'))).toBe(false)
    expect(isRawObservation(row(6, 'refresh_confirmed'))).toBe(false)
  })

  it('同一公招位连续 slot_observed 只保留最新一条并计数', () => {
    const rows = [
      row(5, 'slot_observed', { slot: 2, payload: { state: 'available' } }),
      row(4, 'slot_observed', { slot: 2, payload: { state: 'available' } }),
      row(3, 'slot_observed', { slot: 2, payload: { state: 'available' } }),
      row(2, 'result_observed', { slot: 2, payload: { name: '炎熔', stars: 3 } }),
      row(1, 'slot_observed', { slot: 2, payload: { state: 'available' } })
    ]
    const collapsed = collapseRepeatedEvents(rows)
    expect(collapsed.map((item) => [item.row.id, item.repeat])).toEqual([
      [5, 3],
      [2, 1],
      [1, 1]
    ])
  })

  it('同组标签按编号合并，跨位或内容不同则保留', () => {
    const tags = [{ tag: '高级资深干员' }, { tag: '输出' }]
    const rows = [
      row(4, 'tags_observed', { slot: 3, tag_group_id: 'a', payload: { tags } }),
      row(3, 'tags_observed', {
        slot: 3,
        tag_group_id: 'a',
        payload: { tags: [{ tag: '输出' }, { tag: '高级资深干员' }] }
      }),
      row(2, 'tags_observed', { slot: 3, tag_group_id: 'a', payload: { tags: [{ tag: '输出' }] } }),
      row(1, 'tags_observed', { slot: 2, tag_group_id: 'a', payload: { tags: [{ tag: '输出' }] } })
    ]
    const collapsed = collapseRepeatedEvents(rows)
    expect(collapsed.map((item) => [item.row.id, item.repeat])).toEqual([
      [4, 2],
      [2, 1],
      [1, 1]
    ])
  })

  it('相同文字不能把刷新产生的新组、无编号的观察和不同公招位合为一组', () => {
    const data = { payload: { tags: ['输出', '群攻'] } }
    const rows = [
      row(6, 'tags_observed', { ...data, tag_group_id: 'new' }),
      row(5, 'tags_observed', { ...data, tag_group_id: 'old' }),
      row(4, 'tags_observed', { ...data, tag_group_id: 'old', slot: 2 }),
      row(3, 'tags_observed', data),
      row(2, 'tags_observed', data),
      row(1, 'tags_observed', { ...data, tag_group_id: 'old' })
    ]
    expect(collapseRepeatedEvents(rows).map((e) => [e.row.id, e.repeat])).toEqual([
      [6, 1],
      [5, 2],
      [4, 1],
      [3, 1],
      [2, 1]
    ])
    expect(collapseRepeatedEvents(rows, { groupTags: false })).toHaveLength(6)
  })

  it('非观察类事件不参与折叠，保持原顺序', () => {
    const rows = [row(3, 'result_observed'), row(2, 'result_observed'), row(1, 'refresh_confirmed')]
    expect(collapseRepeatedEvents(rows)).toEqual([
      { row: rows[0], repeat: 1 },
      { row: rows[1], repeat: 1 },
      { row: rows[2], repeat: 1 }
    ])
  })
})
