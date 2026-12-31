import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  createRecruitmentOverview,
  describeRecord,
  emptyOverview,
  formatDuration,
  normalizeOverview
} from './overview'

afterEach(() => vi.useRealTimers())

function sample(name = '炎熔') {
  return {
    ...emptyOverview(),
    generated_at: 1793102400,
    recent_events: [{ id: 1, slot: 1, kind: 'result_observed', payload: { name, stars: 3 } }]
  }
}

describe('公招快照读取', () => {
  it('保留四个未知公招位，不把未观察当作空闲', () => {
    expect(emptyOverview().slots.map((row) => [row.slot, row.state, row.observed_at])).toEqual([
      [1, 'unknown', null],
      [2, 'unknown', null],
      [3, 'unknown', null],
      [4, 'unknown', null]
    ])
  })

  it('补齐缺失公招位，限制近期记录数量，并保留后端观察状态', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2030-01-01'))
    const result = normalizeOverview({
      generated_at: 1000,
      slots: [{ slot: 2, state: 'recruiting', observed_at: 900, expected_finish_at: 950 }],
      recent_events: Array.from({ length: 80 }, (_, index) => ({ id: 80 - index }))
    })
    expect(result.slots).toHaveLength(4)
    expect(result.slots[0].state).toBe('unknown')
    expect(result.slots[1].state).toBe('recruiting')
    expect(result.slots[1].expected_finish_at).toBe(950)
    expect(result.recent_events).toHaveLength(50)
  })

  it('保留有效的公招位倒计时读数，将缺失或无效的时间留空', () => {
    const result = normalizeOverview({
      slots: [
        { slot: 1, state: 'recruiting', observed_finish_at: 970, countdown_observed_at: 910 },
        { slot: 2, state: 'recruiting', observed_finish_at: '980', countdown_observed_at: -1 }
      ],
      recent_events: []
    })
    expect(result.slots[0]).toMatchObject({ observed_finish_at: 970, countdown_observed_at: 910 })
    for (const row of result.slots.slice(1)) {
      expect(row).toMatchObject({ observed_finish_at: null, countdown_observed_at: null })
    }
  })

  it('读取失败保留已读取记录并给出重试提示', async () => {
    const axios = {
      get: vi
        .fn()
        .mockResolvedValueOnce({ data: sample() })
        .mockRejectedValueOnce(new Error('offline'))
    }
    const page = createRecruitmentOverview(axios)
    await page.load()
    const previous = page.data.value
    await page.load()
    expect(page.data.value).toBe(previous)
    expect(page.loaded.value).toBe(true)
    expect(page.error.value).toBe('读取公招位和招募记录失败')
    expect(page.loading.value).toBe(false)
    expect(axios.get).toHaveBeenCalledWith(expect.stringContaining('/recruitment/overview'), {
      timeout: 15000
    })
  })

  it('格式无效的响应不覆盖已有快照', async () => {
    const axios = {
      get: vi.fn().mockResolvedValueOnce({ data: sample() }).mockResolvedValueOnce({ data: null })
    }
    const page = createRecruitmentOverview(axios)
    await page.load()
    await page.load()
    expect(page.data.value.recent_events[0].payload.name).toBe('炎熔')
    expect(page.error.value).toBe('读取公招位和招募记录失败')
  })

  it('旧请求晚到不覆盖新快照，也不清除新请求的加载状态', async () => {
    let resolveOld
    let resolveNew
    const axios = {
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
    const page = createRecruitmentOverview(axios)
    const old = page.load()
    const latest = page.load()
    resolveOld({ data: sample('旧记录') })
    await old
    expect(page.loading.value).toBe(true)
    expect(page.loaded.value).toBe(false)
    resolveNew({ data: sample('新记录') })
    await latest
    expect(page.data.value.recent_events[0].payload.name).toBe('新记录')
    expect(page.loading.value).toBe(false)
  })

  it('离开页面后忽略在途响应，也不会启动轮询或再次请求', async () => {
    vi.useFakeTimers()
    let complete
    const axios = {
      get: vi.fn(
        () =>
          new Promise((resolve) => {
            complete = resolve
          })
      )
    }
    const page = createRecruitmentOverview(axios)
    const loading = page.load()
    page.dispose()
    complete({ data: sample() })
    await loading
    await page.load()
    await vi.advanceTimersByTimeAsync(60000)
    expect(page.loaded.value).toBe(false)
    expect(page.data.value.recent_events).toEqual([])
    expect(axios.get).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('公招记录用语和筛选', () => {
  const rows = [
    { id: 3, slot: 1, kind: 'tags_observed', payload: { tags: [{ tag: '高级资深干员' }] } },
    { id: 2, slot: 2, kind: 'result_observed', payload: { name: '炎熔', stars: 3 } },
    { id: 1, slot: 1, kind: 'refresh_confirmed' }
  ]
  it('区分首次识别招募结果与重复识别，提交招募请求后仍需确认是否开始招募', () => {
    expect(describeRecord(rows[1])).toEqual({ title: '获得「炎熔」', stars: 3, detail: '' })
    expect(describeRecord({ ...rows[1], kind: 'result_reobserved' })).toEqual({
      title: '再次识别到「炎熔」',
      stars: 3,
      detail: '重复识别，不计入获得次数'
    })
    expect(
      describeRecord({
        kind: 'start_requested',
        payload: { duration_minutes: 230, selected_tags: [] }
      })
    ).toEqual({ title: '已提交招募请求', tags: [], detail: '3小时50分，未选标签' })
  })
  it('时长只做格式化，未知值保持未知', () => {
    expect(formatDuration(540)).toBe('9小时')
    expect(formatDuration(230)).toBe('3小时50分')
    expect(formatDuration(null)).toBe('时长未记录')
  })
})
