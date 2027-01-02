import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import RecruitPotential from './RecruitPotential.vue'

function render(level, unowned = false) {
  return renderToString(createSSRApp(RecruitPotential, { level, unowned }))
}

describe('干员潜能', () => {
  it.each([1, 2, 3, 4, 5, 6])('用对应的图片显示 %i 潜', async (level) => {
    const html = await render(level)
    expect(html).toContain(`potential-${level - 1}.png`)
    expect(html).toContain(`alt="${level === 6 ? '满潜' : level + '潜'}"`)
  })

  it('未持有、未同步或异常值不会被标成一潜', async () => {
    const unowned = await render(null, true)
    expect(unowned).toContain('未持有')
    expect(unowned).not.toContain('<img')
    for (const value of [null, 0, 1.5, 7]) {
      const html = await render(value)
      expect(html).not.toContain('<img')
      expect(html).not.toContain('未持有')
    }
  })
})
