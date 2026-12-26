import { describe, expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import MetricSummary from './MetricSummary.vue'

const items = [
  { label: '已完成', value: 0, unit: '项' },
  { label: '收益', value: '1,250', unit: '龙门币', note: '与期望相同', highlight: true },
  { label: '耗时', value: null, unit: '分钟' }
]

describe('同一范围内的读数', () => {
  it('保留业务单位和数字格式，区分零和未知', async () => {
    const html = await renderToString(createSSRApp(MetricSummary, { items }))
    expect(html.match(/<dt\b/g)).toHaveLength(3)
    expect(html).toContain('is-highlighted')
    const text = html.replace(/<[^>]*>/g, '').replace(/\s/g, '')
    expect(text).toBe('已完成0项收益1,250龙门币与期望相同耗时—分钟')
  })

  it('首次读取保留标签，数字用占位表示', async () => {
    const html = await renderToString(createSSRApp(MetricSummary, { items, placeholder: true }))
    expect(html).toContain('收益')
    expect(html).not.toContain('1,250')
    expect(html).toContain('skeleton-bone')
  })
})
