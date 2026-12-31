import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  createRecruitmentStatistics,
  emptyStatistics,
  normalizeStatistics,
  number,
  percent,
  statisticsParameters
} from './statistics'

afterEach(() => vi.useRealTimers())

function statistics(starts = 12) {
  const data = emptyStatistics()
  data.summary.starts = starts
  data.coverage.complete_tag_groups = 240
  return data
}

describe('完整历史公招统计', () => {
  it('默认请求全部历史，日期和公招位筛选使用独立的统计参数', () => {
    expect(statisticsParameters()).toEqual({})
    expect(statisticsParameters('7', 3, 1000000)).toEqual({ start: 395200, end: 1000000, slot: 3 })
    expect(() => statisticsParameters('50')).toThrow()
    expect(() => statisticsParameters('all', 5)).toThrow()
  })

  it('读取独立统计接口和全部样本数，绝不截成近期50条', async () => {
    const client = { get: vi.fn().mockResolvedValue({ data: statistics() }) }
    const page = createRecruitmentStatistics(client)
    await page.load({ slot: 2 })
    expect(client.get).toHaveBeenCalledOnce()
    expect(client.get).toHaveBeenCalledWith(expect.stringContaining('/recruitment/statistics'), {
      params: { slot: 2 },
      timeout: 15000
    })
    expect(page.data.value.coverage.complete_tag_groups).toBe(240)
    expect(page.loaded.value).toBe(true)
  })

  it('没有分母时显示横线，真正的0%仍保留', () => {
    expect(percent(null)).toBe('—')
    expect(percent(undefined)).toBe('—')
    expect(percent(0)).toBe('0.00%')
    expect(percent(0.125)).toBe('12.50%')
    expect(number(null)).toBe('—')
    expect(number(0)).toBe('0')
  })

  it('刷新失败和格式错误保留原统计，不把原结果挂到新筛选上', async () => {
    const initial = statistics(14)
    initial.filters.slot = 1
    const client = {
      get: vi
        .fn()
        .mockResolvedValueOnce({ data: initial })
        .mockRejectedValueOnce(new Error('network'))
        .mockResolvedValueOnce({ data: null })
    }
    const page = createRecruitmentStatistics(client)
    await page.load({ slot: 1 })
    const previous = page.data.value
    await page.load({ slot: 2 })
    expect(page.data.value).toBe(previous)
    expect(page.data.value.filters.slot).toBe(1)
    expect(page.error.value).toBe('读取公招统计失败')
    await page.load()
    expect(page.data.value).toBe(previous)
    expect(page.loading.value).toBe(false)
  })

  it('旧请求后到不会替换新范围或清除新范围的加载状态', async () => {
    let oldComplete, currentComplete
    const client = {
      get: vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              oldComplete = resolve
            })
        )
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              currentComplete = resolve
            })
        )
    }
    const page = createRecruitmentStatistics(client)
    const old = page.load({ slot: 1 })
    const current = page.load({ slot: 2 })
    oldComplete({ data: statistics(100) })
    await old
    expect(page.loaded.value).toBe(false)
    expect(page.loading.value).toBe(true)
    currentComplete({ data: statistics(9) })
    await current
    expect(page.data.value.summary.starts).toBe(9)
  })

  it('卸载后丢弃响应，不再请求或启动轮询', async () => {
    vi.useFakeTimers()
    let complete
    const client = {
      get: vi.fn(
        () =>
          new Promise((resolve) => {
            complete = resolve
          })
      )
    }
    const page = createRecruitmentStatistics(client)
    const loading = page.load()
    page.dispose()
    complete({ data: statistics() })
    await loading
    await page.load()
    await vi.advanceTimersByTimeAsync(60000)
    expect(page.loaded.value).toBe(false)
    expect(client.get).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('趋势最多保留90天，但总计不因趋势窗口变小', () => {
    const data = statistics(800)
    data.daily.days = Array.from({ length: 130 }, (_, index) => ({ date: `day-${index}` }))
    expect(normalizeStatistics(data).daily.days).toHaveLength(90)
    expect(normalizeStatistics(data).summary.starts).toBe(800)
    expect(() => normalizeStatistics({ recent_events: [] })).toThrow()
  })
})
