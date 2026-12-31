import { describe, it, expect } from 'vitest'
import { tagDays, readings, tagRows, tagGroups } from './tagStatistics'
import { axesFor, tracePath, columns } from './tagPlot'
import { arrangeCloud, textPositions } from './tagCloud'
import { KNOWN_TAGS } from './tags'

describe('公招标签趋势', () => {
  it('完整日期序列衔接早期记录，空缺日不显示零出现率，累计次数不丢失', () => {
    const days = tagDays({
      tag_history: { earlier_days: { '2026-11-30': { tag_groups: 3, tag_counts: { 输出: 2 } } } },
      daily: {
        days: [
          { date: '2026-12-02', tag_groups: 1, tag_counts: {} },
          { date: '2026-12-03', tag_groups: 2, tag_counts: { 输出: 1 } }
        ]
      }
    })
    expect(days.map((d) => d.date)).toEqual([
      '2026-11-30',
      '2026-12-01',
      '2026-12-02',
      '2026-12-03'
    ])
    const points = (m) => readings(days, ['输出'], m)[0].points
    expect(points('daily')).toEqual([2, null, 0, 1])
    expect(points('rate')).toEqual([200 / 3, null, 0, 50])
    expect(points('total')).toEqual([2, 2, 2, 3])
  })
  it('详情的次数柱和出现率曲线对齐日期，分母随当天完整识别次数变化', () => {
    const days = [
      { date: '2026-11-30', tag_groups: 4, tag_counts: { 输出: 2 } },
      { date: '2026-12-01', tag_groups: 8, tag_counts: { 输出: 2 } }
    ]
    const series = readings(days, ['输出'], 'rate')
    const detail = axesFor(340, 190, 'rate', series, days, true)
    const bars = columns(series[0].raw, detail)
    expect(bars[0].h).toBe(bars[1].h)
    expect(bars[1].x + bars[1].width / 2).toBeCloseTo(detail.x(1))
    expect(detail.y(series[0].points[0])).toBeLessThan(detail.y(series[0].points[1]))
    expect(detail.percentages.at(-1).label).toBe('60%')
    expect(axesFor(340, 190, 'rate', series, days).percentages).toHaveLength(0)
  })
  it('低频标签的次数柱留出余量，左右轴共用中线且出现率独立缩放', () => {
    const days = [{ date: '2026-12-01', tag_groups: 2, tag_counts: { 支援: 1 } }]
    const series = readings(days, ['支援'], 'rate')
    const scale = axesFor(900, 590, 'rate', series, days, true)
    expect(scale.horizontal.map((tick) => tick.label)).toEqual(['0', '1', '2', '3', '4'])
    expect(columns([1], scale)[0].h).toBeCloseTo((scale.base - scale.top) / 4)
    expect(scale.percentages[1]).toEqual({ label: '30%', py: scale.yCount(2) })
    const compact = axesFor(340, 110, 'rate', series, days, true)
    expect(compact.horizontal.map((tick) => tick.label)).toEqual(['0', '1', '2'])
  })
  it('一天的柱居中，多日缺记录时曲线断开', () => {
    const days = [{ date: '2026-11-30', tag_groups: 3, tag_counts: { 输出: 2 } }]
    const scale = axesFor(340, 125, 'daily', readings(days, ['输出'], 'daily'), days)
    expect(scale.x(0)).toBe((scale.left + scale.right) / 2)
    expect(scale.vertical).toHaveLength(1)
    const path = tracePath([1, 0, null, 0, 1], scale).d
    expect(path.match(/M/g)).toHaveLength(2)
    expect(path).not.toMatch(/NaN|Infinity/)
  })
  it('分类覆盖全部公招标签，无出现记录的词也可选，窄屏和宽屏能容纳全部标签', () => {
    const rows = tagRows({
      tags: KNOWN_TAGS.map((tag, i) => ({ tag, count: Math.max(1, 29 - i) }))
    })
    expect(tagGroups(rows).map((g) => [g.label, g.items.length])).toEqual([
      ['资质', 3],
      ['职业', 8],
      ['位置', 2],
      ['词缀', 16]
    ])
    expect(tagRows({ tags: [] }).every((row) => row.n === 0)).toBe(true)
    expect(textPositions(rows, 100)).toHaveLength(rows.length)
    for (const [w, h] of [
      [690, 320],
      [1100, 350]
    ]) {
      const boxes = arrangeCloud(w, h, rows, 90, false)
      expect(boxes).toHaveLength(29)
      expect(boxes.find((b) => b.n === 29).font).toBeGreaterThan(boxes.find((b) => b.n === 1).font)
      for (const [i, b] of boxes.entries()) {
        expect(
          boxes
            .slice(0, i)
            .some(
              (p) =>
                b.x + b.w > p.x + 0.01 &&
                b.x < p.x + p.w - 0.01 &&
                b.y + b.h > p.y + 0.01 &&
                b.y < p.y + p.h - 0.01
            )
        ).toBe(false)
      }
    }
  })
})
